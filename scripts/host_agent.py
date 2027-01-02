"""Standalone host service. The web app cannot supply commands, paths or Git URLs."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time

PROJECT = Path(__file__).resolve().parents[1]
LOCAL = PROJECT / ".local"
ROOT = LOCAL / "operations"
STATUS = LOCAL / "metrics" / "host.json"
REQUEST = LOCAL / "host.request"
COMPOSE = ("docker","compose","-p","secretary-bot","-f","compose.yaml","-f","deploy/compose.host.yaml",
           "-f",str(ROOT / "live.json"))
TARGETS = {"backend":"api", "telegram":"telegram", "frontend":"web"}
LEGACY = ("docker","compose","-p","secretary-bot","--project-directory",".","-f","deploy/compose.legacy.yaml",
          "-f",str(ROOT / "live.json"))
CWD = dict(cwd=PROJECT, stderr=subprocess.DEVNULL, check=True,
           creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))


def check_compose_env():
    # Compose reads .env from the project even for commands such as ps and stop.
    try:
        info = (PROJECT / ".env").lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PermissionError("Expected a regular .env file owned and writable only by root")


def run(*args, timeout=30, source=None):
    if args[:2] == ("docker", "compose"):
        check_compose_env()
    return subprocess.run(args, **CWD, timeout=timeout, stdin=source or subprocess.DEVNULL,
                          stdout=subprocess.PIPE, encoding="utf-8", errors="replace").stdout.strip()


def write(path, data, public=False):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        tmp.chmod(0o644 if public else 0o600)
        json.dump(data, stream)
        if not public:
            stream.flush()
            os.fsync(stream.fileno())
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def revision():
    return run("git","rev-parse","HEAD")


def repository(remote):
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+)",
                         remote.removesuffix(".git"))
    if not match or match[1].split("/")[1] in (".",".."):
        raise ValueError("Unexpected repository")
    return match[1]


def check_git(current, expected):
    if repository(run("git","remote","get-url","origin")) != expected:
        raise ValueError("Origin changed. Verify the installation.")
    run("git","fetch","--no-tags","--no-recurse-submodules","origin","refs/heads/main", timeout=90)
    latest = run("git","rev-parse","FETCH_HEAD")
    if not all(re.fullmatch("[0-9a-f]{40}", x) for x in (current,latest)):
        raise ValueError("Unexpected revision")
    run("git","merge-base","--is-ancestor",current,latest)
    span = current+".."+latest
    count = int(run("git","rev-list","--count",span))
    commits = run("git","log","-5","--format=%h %s",span).splitlines()
    return dict(latest=latest,count=count,commits=[s[:150] for s in commits],checked=int(time.time()),gitError=False)


def cached_bytes():
    return sum(f.stat().st_size for f in Path("/var/cache/apt/archives").glob("*.deb") if not f.is_symlink())


def dangling():
    ids = run("docker","image","ls","--filter","dangling=true","-q","--no-trunc").splitlines()
    return sorted({i for i in ids if re.fullmatch("sha256:[0-9a-f]{64}", i)})[:50]


def maintenance(refresh=False):
    info = {}
    if refresh:
        run("apt-get","--error-on=any","update",timeout=300)
    try:
        info["packages"] = sum(line.startswith("Inst ") for line in run("apt-get","-s","upgrade").splitlines())
        files = Path("/var/lib/apt/lists")
        info["packageTime"] = int(files.stat().st_mtime)
        info["cache"] = cached_bytes()
    except (OSError, subprocess.SubprocessError):
        info.update(packages=None,cache=None)
    try:
        info.update(images=dangling(),imageTime=int(time.time()))
    except (OSError, subprocess.SubprocessError):
        info.update(images=[],imageTime=None)
    return info


def system():
    total,used,_ = shutil.disk_usage("/")
    rows = []
    for line in run("ps","-eo","pcpu=,rss=,comm=","--sort=-pcpu",timeout=4).splitlines()[:8]:
        cpu,rss,name = line.split(maxsplit=2)
        rows.append(dict(name=re.sub(r"[^a-zA-Z0-9_.+-]","_",name)[:32],cpu=float(cpu),ram=int(rss)*1024))
    return dict(reboot=Path("/run/reboot-required").exists(),disk=[used,total],processes=rows)


def allowed(job, state):
    if not isinstance(job,dict) or set(job) != {"created","action","target","nonce"}:
        return False
    if type(job["created"]) not in (float,int) or not 0 <= time.time()-job["created"] <= 10:
        return False
    action, target = job["action"],job["target"]
    if job["nonce"] != state["nonce"] or state.get("busy"):
        return False
    if action=="check":
        return target is None
    if state["preview"]:
        return False
    if action=="update":
        return bool(state.get("count") and not state.get("gitError") and target == state["latest"])
    if action=="images":
        return bool(target and target==state.get("images"))
    if action=="cache":
        return bool(type(target) is int and target and target==state.get("cache"))
    return action in ("packages","reboot") and target is None


def release_images(sha):
    return {service: f"secretary-managed-{service}:{sha}" for service in TARGETS}


def compose_file(release):
    images = release["images"] if "images" in release else {"secretary":release["image"]}
    return {"services":{name:{"image":tag} for name,tag in images.items()},
            "volumes":{"data":{"external":True,"name":release["volume"]}}}


def layout(release):
    if "images" in release:
        if set(release["images"]) != set(TARGETS):
            raise ValueError("Incomplete release")
        return COMPOSE, tuple(TARGETS)
    return LEGACY, ("secretary",)


def activate(release):
    command, services = layout(release)
    live = ROOT/"live.json"
    # During the first migration a rollback must release the frontend port
    # and stop the new poller before starting the old single-container app.
    if command == LEGACY and live.exists() and "backend" in read(live)["services"]:
        run(*COMPOSE,"stop","-t","30",*TARGETS,timeout=120)
    write(live,compose_file(release))
    run(*command,"up","-d","--no-build","--pull","never","--force-recreate",
        "--wait","--wait-timeout","150",*services,timeout=240)
    for name in services:
        cid = run(*command,"ps","-q",name)
        if not cid or run("docker","inspect","--format","{{.State.Health.Status}}",cid)!="healthy":
            raise RuntimeError("Health check failed")
    # Health alone does not establish which data volume or application images started.
    if not running_release_matches(release):
        raise RuntimeError("Release images or volume changed")
    write(ROOT/"current.json",release)


def stop(release):
    command, services = layout(release)
    run(*command,"stop","-t","30",*services,timeout=120)


def backup(old,new):
    # Leave the previous volume untouched. The new app migrates only its own copy.
    run("docker","volume","create",new["volume"])
    script = ("import shutil, pathlib; p=pathlib.Path; "
              "assert (p('/old/app/master.key').is_file() and p('/old/app/bot.db').is_file()); "
              "assert not list(p('/data/app').iterdir()); "
              "shutil.copytree('/old/app','/data/app',dirs_exist_ok=True,symlinks=True); "
              "assert p('/data/app/bot.db').stat().st_size==p('/old/app/bot.db').stat().st_size")
    image = old["images"]["backend"] if "images" in old else old["image"]
    run("docker","run","--rm","--network","none","--read-only","--cap-drop","ALL","--security-opt",
        "no-new-privileges","--user","10001:10001","--mount","type=volume,src="+old["volume"]+",dst=/old,readonly",
        "--mount","type=volume,src="+new["volume"]+",dst=/data","--entrypoint","python",image,
        "-I","-c",script,timeout=300)


def running_release_matches(release):
    command, services = layout(release)
    for name in services:
        cid = run(*command, "ps", "-q", name)
        if not cid:
            return False
        tag = release["images"][name] if "images" in release else release["image"]
        fields = '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}} {{.Image}}'
        actual = run("docker","inspect","--format",fields,cid).split()
        if name in ("backend", "secretary"):
            if len(actual) != 2 or actual[0] != release["volume"]:
                return False
        if not actual or actual[-1] != run("docker","image","inspect","--format","{{.Id}}",tag):
            return False
    return True


def recover():
    journal = ROOT / "transaction.json"
    if not journal.exists():
        return
    old = read(journal)
    # activate() commits current.json only after the new container is healthy.
    # An interruption between that write and journal cleanup must not discard
    # new data by mounting the previous volume again.
    if read(ROOT / "current.json") == old:
        activate(old)
        result = "rollback"
    else:
        write(ROOT / "previous.json", old)
        result = "updated"
    write(ROOT / "result.json", dict(result=result, backupFailed=False))
    journal.unlink()


def switch(old,new):
    if not running_release_matches(old):
        return "changed"
    journal = ROOT/"transaction.json"
    write(journal,old)
    failure = "rollback"
    try:
        stop(old)
        failure = "backup_failed"
        backup(old,new)
        failure = "rollback"
        activate(new)
    except Exception:
        activate(old)
        result = failure
    else:
        write(ROOT/"previous.json",old)
        result = "updated"
    journal.unlink()
    return result


def deploy(current,target):
    old = read(ROOT/"current.json")
    if old["revision"]!=current or check_git(current,old["repository"])["latest"] != target:
        return "changed"
    new = dict(revision=target, repository=old["repository"],images=release_images(target),
               volume="secretary-bot_data_"+secrets.token_hex(8))
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git","archive","--format=tar",target], **CWD,
                       stdout=archive,stdin=subprocess.DEVNULL,timeout=60)
        for service, stage in TARGETS.items():
            archive.seek(0)
            run("docker", "build", "-f", "backend/Dockerfile", "--target", stage,
                "-t", new["images"][service], "-", source=archive, timeout=1200)
    return switch(old,new)


def perform(job,state):
    action,target = job["action"],job["target"]
    try:
        if action=="check":
            return dict(**check_git(state["revision"],state["repository"]),result="checked")
        if state["preview"]:
            raise ValueError()
        if action=="update":
            result = deploy(state["revision"],target)
            if result=="updated":
                return dict(result=result,revision=target,latest=target,count=0,commits=[],
                            checked=int(time.time()),backupFailed=False,backup=state["revision"])
            outcome = dict(result=result, gitError=result=="changed")
            if result != "changed":
                outcome["backupFailed"] = result=="backup_failed"
            return outcome
        if action=="reboot":
            run("systemctl","reboot")
        elif action=="cache":
            if cached_bytes()!=target:
                return dict(result="changed")
            run("apt-get","clean")
        elif action=="images":
            if dangling()!=target:
                return dict(result="changed")
            # No force, no pruning parent images, no containers or volumes.
            run("docker","image","rm","--no-prune",*target,timeout=120)
        elif action!="packages":
            raise ValueError()
        return dict(result="done",**maintenance(action=="packages"))
    except Exception:
        if (ROOT/"transaction.json").exists():
            return dict(result="recovery")
        return dict(result="failed", **({"gitError":True} if action=="check" else {}))


def initialize():
    if (ROOT/"current.json").exists() or (ROOT/"transaction.json").exists():
        raise SystemExit("Already initialized")
    if run("git","status","--porcelain","--untracked-files=no"):
        raise SystemExit("Use a clean deployment checkout")
    sha = revision()
    repo = repository(run("git","remote","get-url","origin"))
    check_git(sha,repo)
    containers = {name: run("docker","compose","-p","secretary-bot","-f","compose.yaml","ps","-q",name)
                  for name in TARGETS}
    if not all(containers.values()):
        raise SystemExit("Start backend, telegram and frontend before installing the agent")
    cid = containers["backend"]
    volume = run("docker","inspect","--format",'{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}',cid)
    if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]*",volume):
        raise SystemExit("Expected a named /data volume")
    images = release_images(sha)
    for name, tag in images.items():
        run("docker","image","tag",run("docker","inspect","--format","{{.Image}}",containers[name]),tag)
    activate(dict(revision=sha,images=images,volume=volume,repository=repo))


def serve(preview):
    if preview:
        current = revision()
        repo = repository(run("git","remote","get-url","origin"))
    else:
        recover()
        current = read(ROOT/"current.json")["revision"]
        repo = read(ROOT/"current.json")["repository"]
    previous = ROOT/"previous.json"
    saved = ROOT/"result.json"
    state = dict(preview=preview,repository=repo,revision=current,nonce=secrets.token_hex(16),busy=False,
                 backup=read(previous)["revision"] if previous.exists() and not preview else "")
    if saved.exists() and not preview:
        state.update(read(saved))
    future = None
    scan = check = inspect = 0
    with ThreadPoolExecutor(max_workers=1) as pool:
        while True:
            now = time.monotonic()
            if now >= scan:
                scan = now+6
                if preview:
                    if not run("docker","ps","-q","--filter","label=com.docker.compose.project=secretary-preview",
                               "--filter","label=com.docker.compose.service=backend"):
                        return
                else:
                    state.update(system())
            if future and future.done():
                result = future.result()
                if result.get("result")=="recovery":
                    raise RuntimeError("Recovery required")
                if automatic:
                    result.pop("result",None)
                state.update(result,busy=False,stage="")
                if not preview:
                    write(saved,{k:state[k] for k in ("result","backupFailed") if k in state})
                future = None
            if not future:
                job = None
                try:
                    with REQUEST.open("rb") as stream:
                        data = json.loads(stream.read(8193))
                    if allowed(data,state):
                        job = data
                except (OSError,ValueError,OverflowError,RecursionError):
                    pass
                automatic = not job
                if not job and now>=check:
                    job = dict(action="check",target=None)
                if job:
                    if not automatic:
                        state.update(nonce=secrets.token_hex(16),result="")
                    if job["action"]=="check":
                        check = now+1800
                    state.update(busy=True, stage=job["action"])
                    future = pool.submit(perform,job,state.copy())
                elif not preview and now>=inspect:
                    inspect = now+300
                    state.update(busy=True,stage="scan")
                    future = pool.submit(maintenance)
            state["timestamp"]=time.time()
            write(STATUS,state,public=True)
            time.sleep(1)


def main():
    preview = sys.argv[1:]==["--preview"]
    if os.getenv("DOCKER_HOST") or (not preview and (sys.platform!="linux" or os.geteuid()!=0)):
        raise SystemExit("Local Docker and Ubuntu root required for the service")
    if not preview and run("docker","context","inspect","--format","{{.Endpoints.docker.Host}}").strip()!="unix:///var/run/docker.sock":
        raise SystemExit("Use the local system Docker context")
    os.environ.update(GIT_TERMINAL_PROMPT="0",GIT_SSH_COMMAND="ssh -o BatchMode=yes",LC_ALL="C")
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    STATUS.parent.mkdir(mode=0o755,exist_ok=True)
    with (ROOT/"worker.lock").open("a+b") as lock:
        if os.name=="nt":
            import msvcrt
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if sys.argv[1:]==["--init"]:
            REQUEST.touch()
            os.chown(REQUEST,0,10001)
            REQUEST.chmod(0o660)
            initialize()
        elif preview or not sys.argv[1:]:
            serve(preview)
        else:
            raise SystemExit("Use --init once or --preview locally")


if __name__=="__main__":
    main()
