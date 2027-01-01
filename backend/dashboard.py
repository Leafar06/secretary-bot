"""Read-only Linux metrics and filtered snapshots from the local Docker CLI."""
import asyncio
from collections import deque
from datetime import date
from pathlib import Path
import shutil
import time
import os
import platform
import re

from pydantic import BaseModel, ConfigDict, Field


class Stats(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    cpu: float | None
    used: int | None
    limit: int | None
    rx: int | None
    tx: int | None
    read: int | None
    write: int | None
    pids: int | None


class Container(BaseModel):
    id: str = Field(pattern=r"^[0-9a-f]{12}$")
    name: str
    project: str
    service: str
    image: str
    state: str
    status: str
    stats: Stats | None
    restarts: int | None = Field(None, ge=0)
    faults: dict[str, int] | None = None


class Fleet(BaseModel):
    containers: list[Container]
    version: str
    timestamp: int


def docker_snapshot():
    path = os.getenv("SECRETARY_METRICS")
    if not path:
        return {"error": "disabled"}
    try:
        data = Fleet.model_validate_json(Path(path).read_bytes())
        if not -5 <= time.time() - data.timestamp <= 12:
            return {"error": "stale"}
        return data.model_dump()
    except (OSError, ValueError):
        return {"error": "missing"}


def read_network():
    counters = {}
    for line in Path("/host-net").read_text().splitlines()[2:]:
        name, raw = line.strip().split(":", 1)
        if name == "lo" or name.startswith(("docker", "br-", "veth", "virbr", "services", "cni")):
            continue
        fields = raw.split()
        counters[name] = (int(fields[0]), int(fields[8]))
    return counters


def read_io():
    counters = {}
    for line in Path("/proc/diskstats").read_text().splitlines():
        fields = line.split()
        name = fields[2]
        # Only whole devices. Linux diskstats reports sectors in units of 512 bytes.
        if not re.fullmatch(r"(?:[svh]d[a-z]+|xvd[a-z]+|nvme\d+n\d+|mmcblk\d+)", name):
            continue
        counters[name] = (int(fields[5]) * 512, int(fields[9]) * 512)
    return counters


def read_cores():
    result = {}
    for line in Path("/proc/stat").read_text().splitlines()[1:]:
        if not line.startswith("cpu"):
            break
        fields = line.split()
        ticks = [int(v) for v in fields[1:9]]
        result[fields[0]] = sum(ticks), ticks[3] + ticks[4]
    return result


def usage(prev, current):
    if not prev or current[0] <= prev[0]:
        return None
    total = current[0] - prev[0]
    idle = current[1] - prev[1]
    if not 0 <= idle <= total:
        return None
    return round((total - idle) * 100 / total, 2)


def rates(previous, current, seconds):
    keys = previous.keys() & current.keys()
    if not keys or not 0 < seconds <= 10:
        return [None, None]
    return [round(sum(max(0, current[key][i] - previous[key][i]) for key in keys) / seconds)
            for i in (0, 1)]


def counters(reader):
    try:
        return reader()
    except (OSError, ValueError, IndexError):
        return {}


def read_cpu():
    with open("/proc/stat", encoding="ascii") as source:
        # guest times are already included in user/nice.
        values = [int(v) for v in source.readline().split()[1:9]]
    return sum(values), values[3] + values[4]


def read_memory():
    values = {}
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        key, _, value = line.partition(":")
        if key in ("MemTotal", "MemAvailable"):
            values[key] = int(value.split()[0]) * 1024
    total = values["MemTotal"]
    return total - values["MemAvailable"], total


def events(db, limit):
    return [dict(row) for row in db.execute(
        "SELECT id, created, label, kind FROM events ORDER BY id DESC LIMIT ?", (limit,))]


class Overview:
    def __init__(self, folder):
        self.folder = folder
        self.started = time.monotonic()
        self.samples = deque(maxlen=451)
        self.previous = None
        self.memory = None
        self.disk = None
        self.io = deque(maxlen=451)
        self.network = deque(maxlen=451)
        self.cores = []
        self.core_ticks = {}
        self.net_bytes = {}
        self.io_bytes = {}
        self.last = self.started
        self.system = f"{platform.system()} {platform.release()}"

    def sample(self):
        cpu = ram = None
        try:
            total, idle = read_cpu()
            cpu = usage(self.previous, (total, idle))
            self.previous = total, idle
        except (OSError, ValueError, IndexError):
            self.previous = None
        try:
            used, size = read_memory()
            ram = round(used / size * 100, 2)
            self.memory = [used, size]
        except (OSError, KeyError, ValueError, ZeroDivisionError, IndexError):
            self.memory = None
        try:
            disk = shutil.disk_usage(self.folder)
            self.disk = [disk.used, disk.total]
        except OSError:
            self.disk = None
        stamp, now = int(time.time()), time.monotonic()
        self.samples.append([stamp, cpu, ram])
        cores, net, disk = counters(read_cores), counters(read_network), counters(read_io)
        self.cores = [usage(self.core_ticks.get(k), v) for k, v in cores.items()]
        self.network.append([stamp, *rates(self.net_bytes, net, now - self.last)])
        self.io.append([stamp, *rates(self.io_bytes, disk, now - self.last)])
        self.last, self.core_ticks, self.net_bytes, self.io_bytes = now, cores, net, disk

    def system_snapshot(self):
        try:
            uptime = int(float(Path("/proc/uptime").read_text().split()[0]))
            load = list(os.getloadavg())
        except (OSError, IndexError, ValueError, AttributeError):
            uptime = load = None
        return dict(system=self.system, uptime=uptime, load=load, cores=self.cores,
                    samples=list(self.samples), memory=self.memory, disk=self.disk,
                    network=list(self.network), interfaces=sorted(self.net_bytes),
                    io=list(self.io), devices=sorted(self.io_bytes))

    async def collect(self):
        while True:
            await asyncio.sleep(2)
            self.sample()

    def snapshot(self, db):
        day = date.today().isoformat()
        usage = db.execute("""
            SELECT count(*) AS requests, cast(total(tokens) AS INTEGER) AS tokens
            FROM usage WHERE created>=? AND created<date(?, '+1 day') AND provider IS NOT NULL
        """, (day, day)).fetchone()
        return dict(samples=list(self.samples), memory=self.memory, disk=self.disk,
                    uptime=int(time.monotonic() - self.started), events=events(db, 4),
                    day=day, usage=dict(usage), docker=Path("/.dockerenv").exists())
