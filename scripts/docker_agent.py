"""Local CLI worker. The web container can write only the single request file."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time

LOCAL = Path(__file__).resolve().parents[1] / ".local"
METRICS = LOCAL / "metrics"
REQUEST = LOCAL / "request.json"
FORMAT = '\t'.join(('{{.ID}}', '{{.Names}}', '{{.State}}',
                    '{{.Label "com.docker.compose.project"}}', '{{.Label "com.docker.compose.service"}}',
                    '{{.Label "io.secretary-bot.protected"}}'))
INSPECT = ('{{.Id}}\t{{.Name}}\t{{.State.Status}}\t{{.State.StartedAt}}\t'
           '{{index .Config.Labels "com.docker.compose.project"}}\t'
           '{{index .Config.Labels "com.docker.compose.service"}}\t'
           '{{index .Config.Labels "io.secretary-bot.protected"}}')
ALLOWED = {"start": ("created", "exited"), "stop": ("running",), "restart": ("running",)}


def eligible(name, project, service, protected):
    return (bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name))
            and protected != "true"
            and project not in {"secretary-preview", "secretary-bot"}
            and service != "secretary"
            and not name.startswith(("secretary-preview-", "secretary-bot-")))


def targets(output):
    ready = False
    allowed = {}
    for line in output.splitlines():
        cid, name, state, project, service, protected = (line.split("\t") + [""] * 6)[:6]
        if project == "secretary-preview" and service in {"backend", "secretary"} and state == "running":
            ready = True
        if re.fullmatch(r"[0-9a-f]{64}", cid) and eligible(name, project, service, protected):
            allowed[cid] = name
    return allowed if ready else None


def execute(cli, allowed, request):
    cid, action = request.get("id"), request.get("action")
    if (not isinstance(cid, str) or not re.fullmatch("[0-9a-f]{64}", cid) or cid not in allowed
            or not isinstance(action, str) or action not in ALLOWED or request.get("name") != allowed[cid]):
        return "denied"

    def inspect():
        raw = cli("container", "inspect", "--format", INSPECT, cid).rstrip("\r\n")
        actual, name, state, started, project, service, protected = raw.split("\t")
        name = name.removeprefix("/")
        if actual != cid or name != allowed[cid] or not eligible(name, project, service, protected):
            raise ValueError()
        return state, started

    try:
        state, before = inspect()
        if state != request.get("state") or state not in ALLOWED[action]:
            return "changed"
        if not 0 <= time.time() - request["created"] <= 6:
            return "expired"
        cli("container", action, cid, timeout=28)
        state, after = inspect()
        expected = "exited" if action == "stop" else "running"
        if state != expected or (action == "restart" and before == after):
            return "unverified"
        return "ok"
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        return "unverified"


def read_request(nonce):
    try:
        with REQUEST.open("rb") as source:
            data = json.loads(source.read(1025))
        if (isinstance(data, dict) and data.get("nonce") == nonce
                and isinstance(data.get("key"), str) and re.fullmatch("[0-9a-f]{32}", data["key"])
                and isinstance(data.get("created"), (float, int))
                and 0 <= time.time() - data["created"] <= 6):
            return data
    except (ValueError, OSError, OverflowError):
        pass


def run():
    if os.getenv("DOCKER_HOST"):
        raise SystemExit("Use a local Docker context.")
    docker = shutil.which("docker")
    if not docker:
        raise SystemExit("Docker CLI unavailable")
    prefix = [docker]

    def cli(*args, timeout=6):
        return subprocess.run([*prefix, *args], check=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout

    context = cli("context", "show").strip()
    endpoint = cli("context", "inspect", "--format", "{{.Endpoints.docker.Host}}", context).strip()
    if not endpoint.startswith(("npipe://", "unix://")):
        raise SystemExit("Use a local Docker context.")
    prefix.extend(["--context", context])
    nonce, result = secrets.token_hex(16), None
    failures = 0
    while failures < 4:
        try:
            roster = targets(cli("ps", "-a", "--no-trunc", "--format", FORMAT))
            if roster is None:
                failures += 1
                time.sleep(2)
                continue
            failures = 0
            for tick in range(12):
                request = read_request(nonce)
                if tick and not request:
                    time.sleep(.25)
                    continue
                if request:
                    nonce = secrets.token_hex(16)
                    result = dict(key=request["key"], status=execute(cli, roster, request))
                temp = METRICS / "control.tmp"
                temp.write_text(json.dumps(dict(timestamp=time.time(), nonce=nonce,
                                                targets=roster, result=result)), encoding="utf-8")
                temp.replace(METRICS / "control.json")
                if request:
                    break
                time.sleep(.25)
        except (OSError, subprocess.SubprocessError, ValueError):
            failures += 1
            time.sleep(2)


if __name__ == "__main__":
    METRICS.mkdir(exist_ok=True, parents=True)
    with (METRICS / "control.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(0)
        run()
