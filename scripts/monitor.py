"""Local Docker CLI reader for the preview. Never accepts requests from the app."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import threading
import sys

FOLDER = Path(__file__).resolve().parents[1] / ".local" / "metrics"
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


def fault_counts(text):
    # Discard raw lines at the collector. Only fixed category names cross the boundary.
    rules = [("timeout", r"timed? ?out|timeout"), ("memory", r"out of memory|oomkill"),
             ("disk", r"no space left"), ("upstream", r"HTTP(?:/\d(?:\.\d)?)?[\" ]+5\d\d\b"),
             ("error", r"\b(error|exception|fatal|panic)\b")]
    counters = {}
    for line in text.splitlines():
        for name, pattern in rules:
            if re.search(pattern, line, re.I):
                counters[name] = counters.get(name, 0) + 1
                break
    return counters


def recent_faults(prefix, cid):
    with subprocess.Popen([*prefix, "logs", "--since", "15m", "--tail", "100", cid],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as proc:
        timer = threading.Timer(2, proc.kill)
        timer.start()
        try:
            data = proc.stdout.read(131073)
            if len(data) > 131072:
                proc.kill()
                return None
            if proc.wait() == 0:
                return fault_counts(data.decode("utf-8", errors="replace"))
        finally:
            timer.cancel()


def restart_window(history, cid, count, now):
    samples = history.setdefault(cid, [])
    if samples and (count < samples[-1][1] or now - samples[-1][0] > 600):
        samples.clear()
    samples.append((now, count))
    while len(samples)>1 and samples[1][0] <= now-600:
        samples.pop(0)
    return count - samples[0][1]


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
    history, logs = {}, {}
    server = "--server" in sys.argv
    while failures < 10 and missing < 3:
        start = time.monotonic()
        try:
            rows = listing(query("ps", "-a", "--no-trunc", "--format", FORMAT))
            if not server and not any(c["project"] == "secretary-preview" and c["service"] in ("backend", "secretary")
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
            ids = {r["id"] for r in rows}
            for dead in (history.keys() | logs.keys()) - ids:
                history.pop(dead,None)
                logs.pop(dead,None)
            if ids:
                try:
                    counts = query("container","inspect","--format","{{.Id}} {{.RestartCount}}",*sorted(ids))
                    for line in counts.splitlines():
                        cid, count = line.split()
                        restart_window(history, cid[:12], int(count), start)
                except (OSError, subprocess.SubprocessError, ValueError):
                    pass
                cid = min(sorted(ids), key=lambda k:logs.get(k,(-1000,))[0])
                if cid not in logs or start-logs[cid][0] >= 60:
                    logs[cid] = (start, recent_faults(prefix, cid))
            for row in rows:
                samples = history.get(row["id"])
                if samples and samples[-1][0] == start:
                    row["restarts"] = samples[-1][1] - samples[0][1]
                stamp, faults = logs.get(row["id"], (0,None))
                if start-stamp < 120:
                    row["faults"] = faults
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
