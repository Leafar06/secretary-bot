from datetime import date, datetime
from typing import Literal
from pathlib import Path
from weakref import WeakValueDictionary
import sqlite3
import json
import time

from cryptography.fernet import Fernet
from pydantic import BaseModel, ConfigDict, Field
from backend.auth import OwnerAccess

DEFAULT_PROMPT = "Ты мой персональный секретарь. Отвечай по-русски, кратко и по делу. Помогай мне планировать день и формулировать мысли."
SECRETARY_PROMPT = ("Отвечай собеседнику от моего имени, от первого лица. Пиши кратко и доброжелательно. "
                    "Не выдумывай факты и не давай обещаний. Если не хватает информации, задай уточняющий вопрос.")
PROMPT_FIELDS = {"prompt", "owner_prompt", "secretary_prompt"}
ADMIN_PROMPT = ("Ты администратор моего сервера. Отвечай по-русски, кратко и понятно. "
                "Начни с вывода, приведи важные цифры и предложи, что проверить. "
                "Отличай наблюдения от предположений.")


class AlertRules(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    cpu: int | None = Field(90, ge=1, le=100)
    memory: int | None = Field(90, ge=1, le=100)
    disk: int | None = Field(90, ge=1, le=100)
    stopped: bool = True
    unhealthy: bool = True
    missing: bool = True
    restarts: bool = False
    api: bool = False
    balance_cny: float | None = Field(None, gt=0, le=100000, allow_inf_nan=False)
    balance_usd: float | None = Field(None, gt=0, le=100000, allow_inf_nan=False)
    updates: bool = False
    backup: bool = False
    reboot: bool = False
    recovery: bool = True
    delay: Literal[10, 30, 60, 180, 300] = 60


class MemoryLimits(BaseModel, extra="forbid"):
    context: int = Field(10, ge=0, le=40)
    context_chars: int = Field(16000, strict=True, ge=500, le=200000)
    private_hours: int = Field(0, strict=True, ge=0, le=8760)
    group_hours: int = Field(0, strict=True, ge=0, le=8760)
    business_hours: int = Field(0, strict=True, ge=0, le=8760)


class Settings(MemoryLimits):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    name: str = Field("Секретарь", min_length=1, max_length=36)
    prompt: str = Field(DEFAULT_PROMPT, min_length=1, max_length=8000)
    owner_prompt: str = Field(DEFAULT_PROMPT, min_length=1, max_length=8000)
    secretary_prompt: str = Field(SECRETARY_PROMPT, min_length=1, max_length=8000)
    admin_prompt: str = Field(ADMIN_PROMPT, min_length=1, max_length=8000)
    admin_enabled: bool = Field(False, strict=True)
    admin_sources: Literal["all", "server", "docker"] = "all"
    admin_ai: bool = Field(False, strict=True)
    admin_private: bool = Field(False, strict=True)
    alerts: AlertRules = Field(default_factory=AlertRules)
    docker_access: dict[str, Literal["panel", "both"]] = Field(default_factory=dict)
    welcome: str = Field("Привет! Я твой личный секретарь. Чем могу помочь?", min_length=1, max_length=500)
    model: str = Field("openrouter/free", pattern=r"^[\w./:@+-]+$", max_length=200)
    temperature: float = Field(0.7, ge=0, le=2)
    max_tokens: int = Field(1024, ge=64, le=8192)
    search_mode: Literal["off", "owner", "groups", "all"] = "owner"
    limit: float = Field(1, ge=0, le=10000)
    owner: str = Field("", pattern=r"^([1-9]\d{0,15})?$")
    detached_owner: str = ""
    owner_username: str = ""
    token: str = Field("", max_length=200)
    key: str = Field("", max_length=512)
    username: str = ""
    provider: Literal["openrouter", "openai", "anthropic", "gemini", "deepseek", "groq", "mistral", "custom"] = "openrouter"
    base_url: str = Field("", max_length=512)
    protocol: Literal["chat", "messages", "responses"] = "chat"
    daily_requests: int = Field(0, ge=0, le=1000000)
    voice_mode: Literal["off", "owner", "chats", "secretary", "all"] = "off"
    voice_minutes: int = Field(10, strict=True, ge=1, le=1440)

    def active_rules(self):
        r = self.alerts
        active = {k for k in ("balance_cny","balance_usd","api","updates","backup") if getattr(r,k)}
        if self.admin_sources != "docker":
            active.update(k for k in ("cpu","memory","disk","reboot") if getattr(r,k))
        if self.admin_sources != "server":
            active.update(k for k in ("stopped","unhealthy","missing","restarts") if getattr(r,k))
        return active

    def has_alert_rules(self):
        return bool(self.active_rules())

    def needs_telegram_proof(self, recent_code):
        return bool(self.owner or self.detached_owner) and not recent_code

    def instruction_for(self, channel):
        if channel.startswith("business:"):
            return self.secretary_prompt
        prompt = self.owner_prompt if channel == f"private:{self.owner}" else self.prompt
        return f"Твоё имя — {self.name}.\n{prompt}"


class ContextVersion:
    """Shared by pending replies in one channel until that context is reset."""


class Store:
    def __init__(self, folder: Path):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = folder / "master.key"
        if not key.exists():
            with key.open("xb") as f:
                f.write(Fernet.generate_key())
        self.cipher = Fernet(key.read_bytes())
        self.db = sqlite3.connect(folder / "bot.db")
        self.db.row_factory = sqlite3.Row
        self.access = OwnerAccess(self.db, self.cipher)
        # Pending sends hold the only strong references, so idle chats need no bookkeeping.
        self._context_versions = WeakValueDictionary()
        self.alert_revision = 0
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS context_cache (
                channel TEXT, anchor INTEGER, data BLOB, PRIMARY KEY(channel, anchor)
            );
            CREATE TABLE IF NOT EXISTS secretary_contacts (
                uid TEXT PRIMARY KEY, label BLOB, prompt BLOB, updated INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS context_resets (
                channel TEXT PRIMARY KEY, cleared_at INTEGER
            );
            CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, data BLOB);
            CREATE TABLE IF NOT EXISTS alert_state (id INTEGER PRIMARY KEY, data BLOB);
            CREATE TABLE IF NOT EXISTS runtime (id INTEGER PRIMARY KEY, enabled INTEGER);
            CREATE TABLE IF NOT EXISTS usage (created TEXT, tokens INTEGER, cost REAL, model TEXT);
            CREATE TABLE IF NOT EXISTS voice_usage (day TEXT PRIMARY KEY, seconds INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS usage_created ON usage(created);
            CREATE TABLE IF NOT EXISTS deepseek_balance (
                account BLOB, day TEXT, first BLOB, latest BLOB, PRIMARY KEY(account, day)
            );
            CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, created TEXT, label TEXT, kind TEXT);
        """)
        row = self.db.execute("SELECT data FROM settings WHERE id=1").fetchone()
        raw = json.loads(self.cipher.decrypt(row[0])) if row else {}
        # Older installations stored a separate provider activation flag.
        raw.pop("live", None)
        # Preserve the old instruction independently for each existing conversation type.
        if "prompt" in raw:
            raw.setdefault("owner_prompt", raw["prompt"])
            raw.setdefault("secretary_prompt", raw["prompt"])
        self.settings = Settings.model_validate(raw)
        if "updated" not in {r[1] for r in self.db.execute("PRAGMA table_info(context_cache)")}:
            # Existing snapshots have no timestamp. Start retention from migration.
            with self.db:
                self.db.execute("ALTER TABLE context_cache ADD COLUMN updated INTEGER NOT NULL DEFAULT 0")
                self.db.execute("UPDATE context_cache SET updated=?", (int(time.time()),))
        self.expire_context()
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(usage)")}
        if "provider" not in columns:
            self.db.execute("ALTER TABLE usage ADD COLUMN provider TEXT DEFAULT 'openrouter'")
        for field in ("prompt", "completion", "cached", "uncached", "reasoning"):
            if field not in columns:
                self.db.execute(f"ALTER TABLE usage ADD COLUMN {field} INTEGER")

    def save(self, settings, *, keep_digest=None):
        previous = self.settings.owner or self.settings.detached_owner
        transfer = bool(previous and settings.owner and previous != settings.owner)
        disconnected = bool(self.settings.owner and not settings.owner)
        binding = (self.settings.owner, self.settings.token) != (settings.owner, settings.token)
        if disconnected or transfer:
            settings = settings.model_copy(update={"admin_enabled": False, "admin_private": False, "admin_ai": False,
                                                  "voice_mode": "off", "search_mode": "owner",
                                                  "docker_access": {},
                                                  "alerts": settings.alerts.model_copy(update={"enabled": False})})
        if binding:
            # Keep the prior ID encrypted while disconnected so a later transfer
            # cannot accidentally preserve the previous owner's password.
            settings = settings.model_copy(update={"detached_owner": "" if settings.owner else previous})
        changed = any(getattr(settings, key) != getattr(self.settings, key)
                      for key in ("owner", "token", "admin_enabled", "admin_sources", "alerts"))
        changed |= (settings.key,settings.provider) != (self.settings.key,self.settings.provider)
        data = self.cipher.encrypt(settings.model_dump_json().encode())
        with self.db:
            self.db.execute("REPLACE INTO settings VALUES (1,?)", (data,))
            if changed:
                self._update_alert_state(settings)
            if binding:
                self.db.execute("DELETE FROM secretary_contacts")
                self.access.revision += 1
                self.db.execute("DELETE FROM login_code")
                if transfer:
                    self.db.execute("DELETE FROM sessions")
                    self.db.execute("REPLACE INTO administrator VALUES (1,NULL)")
                    self.db.execute("DELETE FROM failed_logins")
                elif keep_digest:
                    self.db.execute("DELETE FROM sessions WHERE digest<>?", (keep_digest,))
                elif self.settings.owner:
                    self.db.execute("DELETE FROM sessions")
                    if disconnected:
                        self.db.execute("REPLACE INTO administrator VALUES (1,NULL)")
            if not settings.token:
                self.db.execute("DELETE FROM runtime")
            fields = ("provider", "base_url", "protocol", "token", "owner")
            if (any(getattr(settings, k) != getattr(self.settings, k) for k in fields)
                    or bool(settings.key) != bool(self.settings.key)
                    or bool(settings.context) != bool(self.settings.context)):
                self._clear_context(None)
            elif any(getattr(settings, k) != getattr(self.settings, k) for k in MemoryLimits.model_fields):
                self._expire(self.settings)
                self._expire(settings)
                if settings.context < self.settings.context or settings.context_chars < self.settings.context_chars:
                    for channel, anchor, blob in self.db.execute("SELECT channel,anchor,data FROM context_cache"):
                        pairs = json.loads(self.cipher.decrypt(blob))
                        limited = self._limit(pairs, settings)
                        if len(limited) != len(pairs):
                            self._write_pairs(channel, anchor, limited)
                if settings.context != self.settings.context or settings.context_chars != self.settings.context_chars:
                    self._context_versions.clear()
                else:
                    for kind in ("private", "group", "business"):
                        field = kind + "_hours"
                        if getattr(settings, field) != getattr(self.settings, field):
                            self._invalidate_context(kind)
        self.settings = settings
        if changed:
            self.alert_revision += 1

    def alert_state(self):
        row = self.db.execute("SELECT data FROM alert_state WHERE id=1").fetchone()
        return json.loads(self.cipher.decrypt(row[0])) if row else {}

    def _update_alert_state(self, settings):
        # Preserve acknowledged incidents when editing other notification rules.
        rules = settings.alerts
        if (not settings.admin_enabled or not rules.enabled or settings.owner != self.settings.owner
                or settings.token != self.settings.token):
            self.db.execute("DELETE FROM alert_state")
            return
        saved = self.alert_state()
        if not saved:
            return
        docker = settings.admin_sources != "server"
        enabled = settings.active_rules()
        if (settings.key,settings.provider) != (self.settings.key,self.settings.provider):
            enabled -= {"api","balance_cny","balance_usd"}
        self._write_alert_state({
            "known": saved["known"] if docker and rules.stopped else [],
            "active": {k: v for k, v in saved["active"].items() if v["rule"] in enabled},
        })

    def _write_alert_state(self, payload):
        data = self.cipher.encrypt(json.dumps(payload, ensure_ascii=False).encode())
        self.db.execute("REPLACE INTO alert_state VALUES(1,?)", (data,))

    def save_alert_state(self, payload):
        with self.db:
            self._write_alert_state(payload)

    def running(self):
        return bool(self.db.execute("SELECT 1 FROM runtime WHERE id=1 AND enabled=1").fetchone())

    def set_running(self, enabled):
        with self.db:
            self.db.execute("REPLACE INTO runtime VALUES(1,?)", (int(enabled),))

    def note_contact(self, sender):
        name = " ".join(sender.get(k, "") for k in ("first_name", "last_name")).strip()
        if sender.get("username"):
            name += " @" + sender["username"]
        label = self.cipher.encrypt(name.strip()[:200].encode())
        with self.db:
            self.db.execute("""INSERT INTO secretary_contacts(uid,label,updated) VALUES(?,?,?)
                ON CONFLICT(uid) DO UPDATE SET label=excluded.label,updated=excluded.updated""",
                (str(sender["id"]), label, time.time_ns()))
            # Never evict configured profiles.
            self.db.execute("""DELETE FROM secretary_contacts WHERE uid IN
                (SELECT uid FROM secretary_contacts WHERE prompt IS NULL ORDER BY updated DESC LIMIT -1 OFFSET 200)""")

    def contacts(self):
        return [{"uid": r["uid"], "name": self.cipher.decrypt(r["label"]).decode(),
                 "prompt": self.cipher.decrypt(r["prompt"]).decode() if r["prompt"] else ""}
                for r in self.db.execute("SELECT * FROM secretary_contacts ORDER BY updated DESC")]

    def contact_prompt(self, uid):
        row = self.db.execute("SELECT prompt FROM secretary_contacts WHERE uid=?", (uid,)).fetchone()
        if row:
            return self.cipher.decrypt(row[0]).decode() if row[0] else ""

    def set_contact(self, uid, prompt, previous):
        if not self.settings.owner or previous != self.contact_prompt(uid):
            return False
        if prompt != previous:
            with self.db:
                value = self.cipher.encrypt(prompt.encode()) if prompt else None
                self.db.execute("UPDATE secretary_contacts SET prompt=? WHERE uid=?", (value, uid))
                self._clear_context(f"business:{self.settings.owner}:{uid}")
        return True

    def instruction_for(self, channel):
        prefix = f"business:{self.settings.owner}:"
        if self.settings.owner and channel.startswith(prefix):
            return self.contact_prompt(channel[len(prefix):]) or self.settings.secretary_prompt
        return self.settings.instruction_for(channel)

    @staticmethod
    def _limit(pairs, cfg):
        remaining = cfg.context_chars
        keep = []
        for question, answer in reversed(pairs):
            size = len(question) + len(answer)
            # A turn that cannot fit even on its own must not evict the whole conversation.
            if size > cfg.context_chars:
                continue
            if size > remaining or len(keep) >= cfg.context:
                break
            remaining -= size
            keep.append([question, answer])
        return keep[::-1]

    def _expire(self, cfg):
        now = int(time.time())
        for kind in ("group", "business", "private"):
            hours = getattr(cfg, kind + "_hours")
            if hours:
                cutoff = now - hours * 3600
                self.db.execute("DELETE FROM context_cache WHERE channel GLOB ? AND updated<=?",
                                (kind + ":*", cutoff))
                if kind == "group":
                    self._quote_cutoff("group:*", cutoff)

    def expire_context(self):
        with self.db:
            self._expire(self.settings)

    def channels(self):
        self.expire_context()
        return [r[0] for r in self.db.execute(
            "SELECT channel FROM context_cache GROUP BY channel ORDER BY max(updated) DESC")]

    def context(self, channel, anchor):
        if anchor is None or not self.settings.context:
            return []
        row = self.db.execute("SELECT data,updated FROM context_cache WHERE channel=? AND anchor=?",
                              (channel, anchor)).fetchone()
        if not row:
            return []
        hours = getattr(self.settings, channel.partition(":")[0] + "_hours", 0)
        if hours and row["updated"] <= time.time() - hours * 3600:
            self.expire_context()
            return []
        return self._limit(json.loads(self.cipher.decrypt(row["data"])), self.settings)

    def _write_pairs(self, channel, anchor, pairs, *, updated=None):
        if not pairs:
            self.db.execute("DELETE FROM context_cache WHERE channel=? AND anchor=?", (channel, anchor))
            return
        data = self.cipher.encrypt(json.dumps(pairs, ensure_ascii=False).encode())
        if updated is None:
            self.db.execute("UPDATE context_cache SET data=? WHERE channel=? AND anchor=?", (data, channel, anchor))
        else:
            self.db.execute("REPLACE INTO context_cache(channel,anchor,data,updated) VALUES(?,?,?,?)",
                            (channel, anchor, data, updated))

    def remember(self, channel, anchor, pairs):
        if not pairs or not self.settings.context:
            return
        with self.db:
            self._write_pairs(channel, anchor, self._limit(pairs, self.settings), updated=int(time.time()))
            # Private chats have one rolling snapshot. Group replies are immutable branches.
            if anchor:
                self.db.execute("""DELETE FROM context_cache WHERE anchor<>0 AND rowid <= (
                    SELECT rowid FROM context_cache WHERE anchor<>0 ORDER BY rowid DESC LIMIT 1 OFFSET 1000
                )""")

    def allow_quote(self, channel, sent_at):
        # Telegram includes the original text even after we discard a branch.
        if self.settings.group_hours and sent_at <= time.time() - self.settings.group_hours * 3600:
            return False
        cutoff = self.db.execute(
            "SELECT max(cleared_at) FROM context_resets WHERE channel IN ('*','group:*',?)",
            (channel,)).fetchone()[0]
        return cutoff is None or sent_at > cutoff

    def _quote_cutoff(self, scope, cutoff):
        self.db.execute("""INSERT INTO context_resets VALUES (?,?) ON CONFLICT(channel)
            DO UPDATE SET cleared_at=max(cleared_at,excluded.cleared_at)""", (scope, cutoff))

    def context_version(self, channel):
        return self._context_versions.setdefault(channel, ContextVersion())

    def _invalidate_context(self, scope):
        if scope is None:
            self._context_versions.clear()
        elif scope in ("private", "group", "business"):
            for channel in list(self._context_versions):
                if channel.startswith(scope + ":"):
                    self._context_versions.pop(channel, None)
        else:
            self._context_versions.pop(scope, None)

    def _clear_context(self, channel):
        self._invalidate_context(channel)
        # Reset both the local cache and Telegram's fallback quotes in the caller's transaction.
        if channel is None:
            self.db.execute("DELETE FROM context_cache")
            self.db.execute("DELETE FROM context_resets")
        elif channel in ("private", "business", "group"):
            self.db.execute("DELETE FROM context_cache WHERE channel GLOB ?", (channel + ":*",))
            if channel == "group":
                self._quote_cutoff("group:*", int(time.time()))
        else:
            self.db.execute("DELETE FROM context_cache WHERE channel=?", (channel,))
        if channel is None or channel.startswith("group:"):
            self._quote_cutoff(channel or "*", int(time.time()))

    def forget(self, channel=None):
        with self.db:
            self._clear_context(channel)

    def event(self, label, kind="info"):
        with self.db:
            self.db.execute("INSERT INTO events(created,label,kind) VALUES(?,?,?)",
                            (datetime.now().isoformat(), label, kind))
            self.db.execute("DELETE FROM events WHERE id <= (SELECT max(id)-100 FROM events)")

    def record(self, cfg, tokens, cost, details=(None,) * 5):
        with self.db:
            self.db.execute("""INSERT INTO usage(created,tokens,cost,model,provider,
                            prompt,completion,cached,uncached,reasoning) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                            (datetime.now().isoformat(), tokens, cost, cfg.model, cfg.provider, *details))

    def voice_today(self):
        row = self.db.execute("SELECT seconds FROM voice_usage WHERE day=?", (date.today().isoformat(),)).fetchone()
        return row[0] if row else 0

    def reserve_voice(self, seconds):
        day = date.today().isoformat()
        with self.db:
            self.db.execute("DELETE FROM voice_usage WHERE day < ?", (day,))
            self.db.execute("""INSERT INTO voice_usage VALUES(?,?)
                ON CONFLICT(day) DO UPDATE SET seconds=seconds+excluded.seconds""", (day, seconds))
        return day

    def adjust_voice(self, day, delta):
        if delta:
            with self.db:
                self.db.execute("UPDATE voice_usage SET seconds=seconds+? WHERE day=?", (delta, day))

    def today(self):
        return self.db.execute("""SELECT count(*) AS requests,
            coalesce(sum(CASE WHEN provider='openrouter' THEN cost ELSE 0 END),0) AS cost,
            count(CASE WHEN provider='openrouter' AND cost IS NULL THEN 1 END) AS unknown
            FROM usage WHERE created>=? AND provider IS NOT NULL""", (date.today().isoformat(),)).fetchone()
