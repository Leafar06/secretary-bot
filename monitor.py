"""Local Docker CLI reader for the preview. Never accepts requests from the app."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

FOLDER = Path(__file__).resolve().parent / ".local" / "metrics"
FIELDS = ("ID", "Names", "Image", "State", "Status")
FORMAT = "\t".join(["{{." + field + "}}" for field in FIELDS] +
                   ['{{.Label "com.docker.compose.project"}}', '{{.Label "com.docker.compose.service"}}'])


def byte_count(text):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmgtpe]?)(i?)b", text.strip(), re.I)
    if not match:
        return None
    value, power, binary = match.groups()
    return round(float(value) * (1024 if binary else 1000) ** " kmgtpe".find(power.lower() or " "))


def pair(stats, key):
    left, _, right = stats.get(key, "").partition("/")
    return byte_count(left), byte_count(right)


def measure(stats):
    used, limit = pair(stats, "MemUsage")
    rx, tx = pair(stats, "NetIO")
    read, write = pair(stats, "BlockIO")
    try:
        cpu = float(stats["CPUPerc"].rstrip("%"))
    except (KeyError, ValueError):
        cpu = None
    if cpu is not None and not math.isfinite(cpu):
        cpu = None
    tasks = stats.get("PIDs", "")
    return dict(cpu=cpu, used=used, limit=limit, rx=rx, tx=tx, read=read,
                write=write, pids=int(tasks) if tasks.isdigit() else None)


def listing(text):
    rows = []
    for line in text.splitlines():
        # Docker strips trailing empty columns for containers outside Compose.
        parts = line.split("\t")
        if len(parts) < 5 or not re.fullmatch("[0-9a-f]{12,64}", parts[0]):
            continue
        cid, name, image, state, status, project, service = (parts + ["", ""])[:7]
        rows.append(dict(id=cid[:12], name=name, image=image, state=state, status=status,
                         project=project, service=service, stats=None))
    return rows


def acquire(lock):
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def run():
    if os.getenv("DOCKER_HOST"):
        raise SystemExit("Use a local Docker context.")
    docker = shutil.which("docker")
    if not docker:
        raise SystemExit("Docker CLI is unavailable")
    prefix = [docker]

    def query(*args):
        return subprocess.run([*prefix, *args], check=True, timeout=9, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout

    context = query("context", "show").strip()
    endpoint = query("context", "inspect", "--format", "{{.Endpoints.docker.Host}}", context).strip()
    if not endpoint.startswith(("npipe://", "unix://")):
        raise SystemExit("Use a local Docker context.")
    prefix.extend(["--context", context])
    failures = missing = 0
    version = None
    while failures < 10 and missing < 3:
        start = time.monotonic()
        try:
            rows = listing(query("ps", "-a", "--no-trunc", "--format", FORMAT))
            if not any(c["project"] == "secretary-preview" and c["service"] == "secretary"
                       and c["state"] in ("running", "restarting") for c in rows):
                missing += 1
                time.sleep(2)
                continue
            missing = 0
            if not version:
                version = query("version", "--format", "{{.Server.Version}}").strip()
            raw = query("stats", "--no-stream", "--format", "{{json .}}")
            stats = {record["ID"][:12]: measure(record)
                     for record in map(json.loads, raw.splitlines())}
            for row in rows:
                if row["state"] == "running":
                    row["stats"] = stats.get(row["id"])
            temp = FOLDER / "snapshot.tmp"
            temp.write_text(json.dumps(dict(timestamp=int(time.time()), version=version,
                                            containers=rows), allow_nan=False), encoding="utf-8")
            temp.replace(FOLDER / "snapshot.json")
            failures = 0
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            failures += 1
            version = None
        time.sleep(max(0.25, 2 - (time.monotonic() - start)))


if __name__ == "__main__":
    FOLDER.mkdir(exist_ok=True, parents=True)
    with (FOLDER / "watcher.lock").open("a+b") as lock:
        try:
            acquire(lock)
        except OSError:
            raise SystemExit(0)
        run()
