"""Owner-only notifications from the existing monitor. No model calls or Docker control."""
import asyncio
import time
from decimal import Decimal

from backend.dashboard import docker_snapshot
from backend.providers import Problem
from backend.operations import host_status


def ready(bot):
    cfg = bot.store.settings
    return bool(cfg.token and cfg.owner and cfg.admin_enabled and not bot.pairing and bot.status == "on")


async def deliver(bot, text):
    if not ready(bot):
        raise Problem("Подключите Telegram, запустите бота и включите администратора.")
    cfg = bot.store.settings
    await bot.tg(cfg.token, "sendMessage", chat_id=int(cfg.owner), text=text,
                 protect_content=True, link_preview_options={"is_disabled": True})


class AlertEngine:
    def __init__(self, bot):
        self.bot = bot
        self.store = bot.store
        self.reset()

    def reset(self):
        self.revision = self.store.alert_revision
        saved = self.store.alert_state()
        self.known = set(saved.get("known", []))
        self.active = saved.get("active", {})
        self.pending = {}
        self.last = None
        self.retry = 0
        self.error = ""
        self.checked = None
        self.docker_error = None

    def sync(self):
        if self.revision != self.store.alert_revision:
            self.reset()

    def public(self):
        self.sync()
        return dict(active=[item["label"] for item in self.active.values()], pending=len(self.pending),
                    checked=self.checked, error=self.error, dockerError=self.docker_error)

    def persist(self):
        self.store.save_alert_state(dict(known=sorted(self.known), active=self.active))

    def server_checks(self, rules):
        monitor = self.bot.overview
        stamp, cpu, memory = monitor.samples[-1]
        if not -5 <= time.time() - stamp <= 12:
            return {}
        disk = monitor.disk
        used = 100 * disk[0] / disk[1] if disk and disk[1] else None
        checks = {}
        for key, title, value in (("cpu", "CPU", cpu), ("memory", "Память", memory), ("disk", "Диск", used)):
            limit = getattr(rules, key)
            if value is not None and limit is not None:
                checks[key] = (value >= limit, f"{title} · {value:.1f}% (порог {limit}%)", key)
        return checks

    def docker_checks(self, rules, fleet):
        checks = {}
        self.docker_error = fleet.get("error")
        if rules.missing and self.docker_error != "disabled":
            checks["collector"] = (bool(self.docker_error),
                                   "Docker · нет свежих данных" if self.docker_error else "Docker · данные поступают",
                                   "missing")
        # Missing observations are not evidence that a container stopped or recovered.
        if self.docker_error:
            return checks
        rows = {row["name"]: row for row in fleet["containers"]}
        if rules.restarts:
            for name, row in rows.items():
                if row.get("restarts") is not None:
                    bad = row["restarts"] >= 3
                    checks["restarts:"+name] = (bad, " ".join(name.split())[:80] +
                        (" · 3 и более перезапуска за 10 минут" if bad else " · частые перезапуски прекратились"), "restarts")
        if rules.stopped:
            new = {name for name, row in rows.items() if row["state"] in ("running", "restarting", "dead")}
            if new - self.known:
                self.known.update(new)
                self.persist()
        for name in self.known | rows.keys():
            row = rows.get(name, {})
            state = row.get("state")
            status = row.get("status", "")
            reason = None
            if rules.stopped and name in self.known and state != "running":
                reason = {None: "контейнер отсутствует", "restarting": "перезапускается",
                          "paused": "приостановлен", "dead": "сбой"}.get(state, "остановлен")
            elif state != "running":
                continue
            elif rules.unhealthy and "(unhealthy)" in status:
                reason = "не прошёл проверку состояния"
            elif rules.unhealthy and "health: starting" in status:
                continue
            label = " ".join(name.split())[:100]
            checks["container:" + name] = (bool(reason), f"{label} · {reason or 'работает'}",
                                           "unhealthy" if state == "running" else "stopped")
        return checks

    def extra_checks(self, cfg):
        enabled = cfg.active_rules()
        checks = {}
        if "api" in enabled and self.bot.api_failed is not None:
            bad = self.bot.api_failed
            checks["api"] = (bad, "API модели · " + ("последний запрос завершился ошибкой" if bad else "ответ получен"), "api")
        if enabled & {"balance_cny","balance_usd"}:
            for currency, row in self.bot.finance.fresh_balance().items():
                rule = "balance_" + currency.lower()
                if rule in enabled:
                    limit = getattr(cfg.alerts, rule)
                    total = row["total_balance"]
                    checks[rule] = (Decimal(total) <= Decimal(str(limit)),
                                    f"DeepSeek · {total} {currency} (порог {limit:g})", rule)
        if enabled & {"updates","backup","reboot"}:
            host = host_status()
            if host:
                for rule,key,bad,good in (
                    ("backup","backupFailed","Ошибка резервного копирования перед обновлением","Резервная копия создана"),
                    ("reboot","reboot","Ubuntu запрашивает перезагрузку","Перезагрузка больше не требуется")):
                    if rule in enabled and host.get(key) is not None:
                        checks[rule] = (host[key],bad if host[key] else good,rule)
                if "updates" in enabled and host.get("count") is not None and not host.get("gitError"):
                    bad = host["count"]>0
                    checks["updates"] = (bad, "GitHub · " + ("доступна версия "+host["latest"][:10]
                                         if bad else "установлена актуальная версия"),"updates")
        return checks

    async def check(self, now):
        self.sync()
        cfg = self.store.settings
        rules = cfg.alerts
        if not rules.enabled or not ready(self.bot):
            self.pending.clear()
            self.last = None
            return
        if not cfg.has_alert_rules():
            self.pending.clear()
            self.checked = self.last = None
            self.error = "Для выбранного источника нет активных правил. Выберите события или измените источник."
            return
        revision = self.revision
        checks = {}
        if cfg.admin_sources != "server" and (rules.stopped or rules.unhealthy or rules.missing or rules.restarts):
            fleet = await asyncio.to_thread(docker_snapshot)
            if revision != self.store.alert_revision or not ready(self.bot):
                return
            checks.update(self.docker_checks(rules, fleet))
        if cfg.admin_sources != "docker":
            checks.update(self.server_checks(rules))
        checks.update(self.extra_checks(cfg))
        if self.last is not None and now - self.last > 10:
            self.pending.clear()
        self.last = now
        self.checked = int(time.time())
        changes = {}
        # A pending transition is valid only for an uninterrupted sequence of readings.
        for key in self.pending.keys() - checks.keys():
            del self.pending[key]
        for key, (bad, label, rule) in checks.items():
            active = self.active.get(key)
            # A new Docker fault needs its own delay, even during an existing incident.
            # Server labels include varying measurements, not distinct fault types.
            container = key.startswith("container:") or key=="updates"
            if (not bad and not active) or (bad and active and (not container or active["label"] == label)):
                self.pending.pop(key, None)
                continue
            transition = (bad, rule, label if container and bad else None)
            previous, since = self.pending.get(key, (None, now))
            if transition != previous:
                self.pending[key] = transition, now
                since = now
            if now - since >= rules.delay:
                changes[key] = bad, label, rule
        if not changes:
            if not self.pending:
                self.retry = 0
                self.error = ""
            return
        if now < self.retry:
            return
        # Combine related transitions, bounding the size of each Telegram message.
        batch = dict(list(changes.items())[:20])
        lines = []
        for bad, title in ((True, "⚠️ Проблема"), (False, "✅ Восстановлено")):
            items = [label for problem, label, _ in batch.values() if problem == bad]
            if items and (bad or rules.recovery):
                lines.append(title + "\n" + "\n".join("• " + item for item in items))
        if lines:
            try:
                await deliver(self.bot, "\n\n".join(lines))
            except Problem as exc:
                if revision == self.store.alert_revision:
                    self.error = str(exc)
                    self.retry = now + 30
                    self.store.event("Не удалось отправить уведомление в Telegram", "error")
                return
        if revision != self.store.alert_revision:
            return
        self.error = ""
        self.retry = 0
        for key, (bad, label, rule) in batch.items():
            del self.pending[key]
            if bad:
                self.active[key] = {"label": label, "rule": rule}
            else:
                self.active.pop(key, None)
        self.persist()
        if lines:
            problem = any(bad for bad, _, _ in batch.values())
            self.store.event("Отправлено предупреждение в Telegram" if problem else
                             "Отправлено уведомление о восстановлении", "error" if problem else "ok")

    async def run(self):
        while True:
            await asyncio.sleep(2)
            try:
                await self.check(time.monotonic())
            except Exception:
                # Keep automatic checks alive after transient I/O failures.
                self.pending.clear()
                self.error = "Не удалось проверить показатели мониторинга."
                await asyncio.sleep(8)
