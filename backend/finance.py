"""Provider-reported DeepSeek balances and response counters."""

import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import json

from backend.providers import Problem, deepseek_balance


def account_id(cfg):
    if cfg.provider == "deepseek" and cfg.key:
        return hashlib.sha256(cfg.key.encode()).digest()
    return None


def token_report(db, start, end):
    # Older releases stored zero for responses without usage and only kept totals.
    rows = db.execute("""
        SELECT substr(created,1,10) AS day, count(*) AS requests,
            count(CASE WHEN tokens>0 OR prompt IS NOT NULL THEN tokens END) AS known,
            sum(tokens) AS tokens,
            CASE WHEN count(prompt)=count(*) THEN sum(prompt) END AS prompt,
            CASE WHEN count(completion)=count(*) THEN sum(completion) END AS completion,
            CASE WHEN count(cached)=count(*) THEN sum(cached) END AS cached,
            CASE WHEN count(uncached)=count(*) THEN sum(uncached) END AS uncached,
            CASE WHEN count(reasoning)=count(*) THEN sum(reasoning) END AS reasoning
        FROM usage WHERE provider='deepseek' AND created>=? AND created<?
        GROUP BY day ORDER BY day DESC""", (start, end))
    daily = {}
    for row in rows:
        entry = dict(row)
        if not entry["known"]:
            entry["tokens"] = None
        daily[entry.pop("day")] = entry
    totals = {key: sum(row[key] or 0 for row in daily.values()) for key in ("requests", "known", "tokens")}
    if not totals["known"]:
        totals["tokens"] = None
    for key in ("prompt", "completion", "cached", "uncached", "reasoning"):
        values = [row[key] for row in daily.values()]
        totals[key] = sum(values) if values and None not in values else None
    return totals, daily


class Finance:
    def __init__(self, store, client):
        self.store = store
        self.client = client
        self.lock = asyncio.Lock()
        self.changed = asyncio.Event()
        self.error = ""
        self.observed = None
        self.available = None

    def fresh_balance(self):
        if self.observed and not self.error:
            account, when, amounts = self.observed
            if account == account_id(self.store.settings) and 0 <= datetime.now().timestamp()-when < 1200:
                return amounts
        return {}

    async def collect(self):
        while True:
            self.changed.clear()
            if account_id(self.store.settings):
                try:
                    await self.refresh()
                except Exception:
                    # A temporary storage failure must not disable future checks.
                    self.error = "Не удалось сохранить данные баланса."
            try:
                async with asyncio.timeout(900):
                    await self.changed.wait()
            except TimeoutError:
                pass

    async def refresh(self, validate=None):
        async with self.lock:
            if validate:
                validate()
            cfg = self.store.settings
            account = account_id(cfg)
            if not account:
                if validate:
                    raise Problem("Подключите DeepSeek в разделе «Нейросеть».")
                return
            try:
                snapshot = await deepseek_balance(self.client, cfg)
            except Problem as exc:
                if account == account_id(self.store.settings):
                    self.error = str(exc)
                return
            if validate:
                validate()
            if account != account_id(self.store.settings):
                return
            now = datetime.now().astimezone()
            snapshot["time"] = now.isoformat()
            blob = self.store.cipher.encrypt(json.dumps(snapshot).encode())
            with self.store.db as db:
                db.execute("""INSERT INTO deepseek_balance VALUES(?,?,?,?)
                           ON CONFLICT(account,day) DO UPDATE SET latest=excluded.latest""",
                           (account, now.date().isoformat(), blob, blob))
                db.execute("DELETE FROM deepseek_balance WHERE day<?", ((now.date()-timedelta(days=29)).isoformat(),))
            self.error = ""
            self.observed = account, now.timestamp(), snapshot["balances"]
            self.available = snapshot["available"]

    def report(self, days):
        if days not in (1, 7, 30):
            raise Problem("Выберите период в 1, 7 или 30 дней.")
        today = date.today()
        start = (today - timedelta(days=days-1)).isoformat()
        end = (today + timedelta(days=1)).isoformat()
        usage, daily = token_report(self.store.db, start, end)
        account = account_id(self.store.settings)
        rows = self.store.db.execute("""SELECT * FROM deepseek_balance
            WHERE account=? AND day>=? AND day<? ORDER BY day""", (account, start, end)).fetchall()
        result = dict(days=days, today=today.isoformat(), usage=usage, balances=[], updated=None,
                      available=None, since=None, error=self.error if account else "")
        def read(blob):
            return json.loads(self.store.cipher.decrypt(blob))

        first = read(rows[0]["first"]) if rows else None
        last = None
        for row in rows:
            last = read(row["latest"])
            daily.setdefault(row["day"], {})["balance"] = {
                currency: item["total_balance"] for currency, item in last["balances"].items()}
        if account and not rows:
            # Between midnight and the next sync, keep the dated account balance
            # visible without using yesterday's value in today's statistics.
            previous = self.store.db.execute("""SELECT latest FROM deepseek_balance
                WHERE account=? AND day<? ORDER BY day DESC LIMIT 1""", (account, start)).fetchone()
            if previous:
                last = read(previous["latest"])
        if last:
            result.update(updated=last["time"], available=last["available"], since=first and first["time"])
            for currency, item in last["balances"].items():
                change = None
                if first and first["time"] != last["time"] and currency in first["balances"]:
                    previous = first["balances"][currency]["total_balance"]
                    change = format(Decimal(item["total_balance"]) - Decimal(previous), "f")
                result["balances"].append(dict(currency=currency, **item, change=change))
        result["daily"] = [dict(day=day, **daily[day]) for day in sorted(daily, reverse=True)]
        return result
