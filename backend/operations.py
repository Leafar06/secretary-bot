"""Authenticated panel side of the fixed host maintenance protocol."""
import os
import secrets
import time
import json
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from backend.providers import Problem


class Process(BaseModel):
    name: str = Field(max_length=32)
    cpu: float
    ram: int


class Host(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    timestamp: float
    nonce: str = Field(pattern="^[a-f0-9]{32}$")
    preview: bool
    repository: str = ""
    busy: bool = False
    result: str = ""
    stage: str = ""
    backupFailed: bool = False
    checked: int | None = None
    revision: str = Field("", pattern="^[a-f0-9]{40}$")
    latest: str = Field("", pattern="^[a-f0-9]{40}$")
    count: int | None = None
    commits: list[str] = []
    gitError: bool = False
    packages: int | None = None
    packageTime: int | None = None
    reboot: bool | None = None
    cache: int | None = None
    disk: list[int] = []
    images: list[str] = []
    imageTime: int | None = None
    processes: list[Process] = []
    backup: str = ""


def host_status(private=False):
    path = os.getenv("SECRETARY_HOST")
    if not path:
        return None
    try:
        host = Host.model_validate_json(Path(path).read_bytes())
        if -3 <= time.time() - host.timestamp <= 20:
            return host.model_dump(exclude=set() if private else {"nonce"})
    except (OSError, ValueError):
        pass
    return None


class HostAction(BaseModel, extra="forbid"):
    action: Literal["check", "update", "packages", "cache", "images", "reboot"]


class Confirmation(BaseModel, extra="forbid"):
    code: str = Field(pattern="^[0-9a-f]{32}$")


class Diagnosis(BaseModel, extra="forbid"):
    question: str = Field(default="", max_length=600)


LABELS = {"check":"Проверить GitHub", "update":"Обновить платформу", "packages":"Обновить индекс пакетов",
          "cache":"Очистить кэш APT", "images":"Удалить образы без тегов", "reboot":"Перезагрузить Ubuntu"}


class Operations:
    def __init__(self):
        self.pending = {}
        self.sent = None

    def status(self):
        host = host_status(private=True)
        if not host:
            return None
        nonce = host.pop("nonce")
        if self.sent and self.sent[0] == nonce:
            # Until the worker rotates the nonce, its published result belongs
            # to an earlier command, even if that result says "done".
            if time.monotonic() < self.sent[1]:
                host.update(busy=True, stage="pending", result="")
            else:
                host["result"] = "unconfirmed"
        return host

    def plan(self, action):
        host = host_status(private=True)
        if not host or not os.getenv("SECRETARY_HOST_REQUEST"):
            raise Problem("Нет свежих данных от агента.")
        # The agent drops requests after ten seconds. A missed request must not
        # permanently disable the panel while the agent keeps its current nonce.
        if host["busy"] or (self.sent and self.sent[0] == host["nonce"] and time.monotonic() < self.sent[1]):
            raise Problem("Дождитесь ответа агента.")
        if host["preview"] and action != "check":
            raise Problem("В локальной копии разрешена только проверка GitHub.")
        target = None
        if action == "update":
            if not host["latest"] or not host["count"] or host["gitError"]:
                raise Problem("Сначала проверьте обновления.")
            target = host["latest"]
        if action == "images":
            if not host["images"]:
                raise Problem("Нет доступных образов.")
            target = host["images"]
        if action == "cache":
            if not host["cache"]:
                raise Problem("Кэш пуст или недоступен.")
            target = host["cache"]
        return dict(action=action, target=target, nonce=host["nonce"])

    def prepare(self, actor, action):
        plan = self.plan(action)
        now = time.monotonic()
        self.pending = {k:v for k,v in self.pending.items() if v[0]>now}
        code = secrets.token_hex(16)
        self.pending[actor] = (now+60, code, plan)
        return dict(code=code, action=action, target=plan["target"])

    def confirm(self, actor, code, store, authorize):
        entry = self.pending.pop(actor, None)
        if not entry or entry[0] <= time.monotonic() or not secrets.compare_digest(code, entry[1]):
            raise Problem("Подтверждение недействительно или устарело.")
        job = entry[2]
        authorize(job["action"])
        if job != self.plan(job["action"]):
            raise Problem("Данные изменились. Проверьте действие заново.")
        try:
            Path(os.environ["SECRETARY_HOST_REQUEST"]).write_text(
                json.dumps(dict(**job, created=time.time())), encoding="utf-8")
        except OSError:
            raise Problem("Не удалось передать действие агенту.") from None
        self.sent = job["nonce"], time.monotonic() + 12
        self.pending.clear()
        store.event("Передано агенту · " + LABELS[job["action"]])
