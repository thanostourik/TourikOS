#!/usr/bin/env python3
import argparse
import ctypes
import http.client
import json
import os
import re
import select
import shlex
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from repos import LAKEBED, REPOS

REPO_ORDER = ("site", "desktop-app", "next-web", "spring-api", "monorepo")
FILESYSTEMS = ("ext4", "xfs", "zfs")
STRATEGIES = ("plain", "reflink", "overlay", "zfs-clone")
VARIANTS = ("stock", "eatmydata", "pg-nosync", "tmpfs-out")
TASKS = ("clone", "install-cold", "install-warm", "build", "typecheck", "test", "git-status", "start",
         "start-desktop", "db-clone", "merge", "worktree")
EXT4_ONLY = {"typecheck", "test", "start", "start-desktop", "merge"}
SINGLE_ELSEWHERE = {"install-cold", "build"}
COLD = {"clone", "install-cold"}
PROVIDES = {"install-cold": "installed", "install-warm": "installed", "build": "built"}
NEEDS = {"clone": (), "install-cold": (), "merge": (), "install-warm": ("installed",), "build": ("installed",)}
REPS = 3
FAST_SECONDS = 2.0
FAST_REPS = 10
LIMIT = 1800
START_LIMIT = 300
POLL = 0.1
PORT_WAIT = 60
APT_WAIT = 900
QUICK_REPOS = ("site",)
BASE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
MIRRORS = Path("/srv/mirrors")
POOL = "bench"
POSTGRES_IMAGE = "postgres:12.15-alpine3.18"
POSTGRES_CONTAINER = "rig-postgres"
PG_NOSYNC = ("-c", "fsync=off", "-c", "synchronous_commit=off", "-c", "full_page_writes=off")
OUT = Path("/var/tmp/rig")
CHECKOUT = Path("/vagrant/.plans")
COPY_TO = CHECKOUT / "scratch" / "rig"
PR_SET_CHILD_SUBREAPER = 36
PNPM_STORE_ON_OTHER_DEVICE = ".pnpm-store"


def sh(command, check=True, **kwargs):
    return subprocess.run(command, shell=isinstance(command, str), check=check, text=True,
                          capture_output=True, **kwargs)


def output(command):
    result = sh(command, check=False)
    return (result.stdout or result.stderr).strip()


def sudo(*args, check=True):
    return sh(["sudo", "-n", *args], check=check)


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def plan(args):
    repos = args.repo or (QUICK_REPOS if args.quick else REPO_ORDER)
    items = []
    for repo in repos:
        for fs in args.fs or FILESYSTEMS:
            for task, strategy, variant in steps(repo, fs):
                if args.task and task not in args.task or args.variant and variant not in args.variant:
                    continue
                reps = 1 if args.quick or (fs != "ext4" and task in SINGLE_ELSEWHERE and not args.reps) else args.reps or REPS
                items.append({"repo": repo, "fs": fs, "task": task, "strategy": strategy, "variant": variant,
                              "reps": reps, "warmup": reps > 1 and task not in COLD,
                              "adaptive": reps == REPS and not args.reps})
    return items


def steps(repo, fs):
    profile = REPOS[repo]
    tasks = profile["tasks"]
    postgres = "postgres" in profile
    found = [("clone", None, "stock"), ("install-cold", None, "stock"), ("install-warm", None, "stock"),
             ("install-warm", None, "eatmydata")]
    found += [(task, None, "stock") for task in ("build", "typecheck", "test") if task in tasks]
    found.append(("git-status", None, "stock"))
    found += [(task, None, "stock") for task in ("start", "start-desktop", "db-clone") if task in tasks]
    if postgres and "db-clone" in tasks:
        found.append(("db-clone", None, "pg-nosync"))
    found.append(("merge", None, "stock"))
    found += [("worktree", strategy, "stock") for strategy in STRATEGIES
              if not (strategy == "reflink" and fs == "ext4" or strategy == "zfs-clone" and fs != "zfs")]
    if postgres and "start" in tasks:
        found.append(("start", None, "pg-nosync"))
    found.append(("build", None, "tmpfs-out"))
    return [step for step in found if fs == "ext4" or (step[0] not in EXT4_ONLY and step[2] != "tmpfs-out")]


def describe(item):
    reps = f"{item['reps']} rep{'s' if item['reps'] > 1 else ''}" + (f" ({FAST_REPS} if the first is under {FAST_SECONDS:g} s)" if item["adaptive"] else "")
    name = item["task"] + (f" {item['strategy']}" if item["strategy"] else "")
    return f"{item['repo']:13} {item['fs']:5} {name:20} {item['variant']:10} {reps}{', warm-up' if item['warmup'] else ''}"


class Cgroups:
    def __init__(self):
        relative = Path("/proc/self/cgroup").read_text().strip().split("::", 1)[1].lstrip("/")
        self.root = Path("/sys/fs/cgroup") / relative
        rig = self.root / "rig"
        rig.mkdir(exist_ok=True)
        (rig / "cgroup.procs").write_text(str(os.getpid()))
        (self.root / "cgroup.subtree_control").write_text("+cpu +memory +pids")
        self.count = 0

    def kill_all(self):
        for group in self.root.iterdir():
            if re.fullmatch(r"m\d+", group.name):
                (group / "cgroup.kill").write_text("1")

    def new(self):
        self.count += 1
        group = self.root / f"m{self.count}"
        group.mkdir()
        return group


class Process:
    def __init__(self, group, command, cwd, env, log):
        self.group = group
        log_fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        self.started = time.monotonic()
        self.pid = os.fork()
        if self.pid == 0:
            try:
                (group / "cgroup.procs").write_text("0")
                os.setsid()
                os.chdir(cwd)
                os.dup2(os.open("/dev/null", os.O_RDONLY), 0)
                os.dup2(log_fd, 1)
                os.dup2(log_fd, 2)
                os.execve("/bin/bash", ["bash", "-c", command], env)
            finally:
                os._exit(127)
        os.close(log_fd)
        self.pidfd = os.pidfd_open(self.pid)
        self.status = None
        self.largest = 0

    def exited(self, timeout):
        if self.status is None and select.select([self.pidfd], [], [], max(timeout, 0))[0]:
            try:
                _, status, usage = os.wait4(self.pid, 0)
            except ChildProcessError:
                self.status = -1
                return True
            self.status = os.waitstatus_to_exitcode(status)
            self.largest = max(self.largest, usage.ru_maxrss * 1024)
        return self.status is not None

    def usage(self):
        cpu = dict(line.split() for line in (self.group / "cpu.stat").read_text().splitlines())
        return int((self.group / "memory.peak").read_text()), int(cpu["usage_usec"]) / 1e6

    def stop(self):
        (self.group / "cgroup.kill").write_text("1")
        deadline = time.monotonic() + 60
        while "populated 1" in (self.group / "cgroup.events").read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.exited(10)
        while True:
            try:
                pid, _, usage = os.wait4(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                break
            self.largest = max(self.largest, usage.ru_maxrss * 1024)
        os.close(self.pidfd)
        self.group.rmdir()


def check_url(check, timeout):
    parts = urlsplit(check["url"])
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    try:
        connection.request("GET", parts.path or "/")
        response = connection.getresponse()
        body = response.read().decode(errors="replace")
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()
    return response.status in check.get("status", (200,)) and check.get("contains", "") in body


def wait_ready(process, ready, log, deadline):
    pending = list(ready)
    while pending:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        check = pending[0]
        passed = (check_url(check, min(remaining, 60)) if "url" in check
                  else check["log"] in Path(log).read_text(errors="replace"))
        if passed:
            pending.pop(0)
        elif process.exited(min(POLL, deadline - time.monotonic())):
            return False
    return True


def listening(port):
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def wait_ports_free(ports):
    deadline = time.monotonic() + PORT_WAIT
    while time.monotonic() < deadline:
        busy = [port for port in ports if listening(port)]
        if not busy:
            return
        time.sleep(0.5)
    raise RuntimeError(f"ports still in use after {PORT_WAIT} s: {busy}")


def pressure():
    values = {}
    for kind in ("cpu", "io"):
        some = Path(f"/proc/pressure/{kind}").read_text().splitlines()[0]
        values[kind] = float(re.search(r"avg10=([\d.]+)", some).group(1))
    return values


class Run:
    def __init__(self, run_id, cgroups):
        self.id = run_id
        self.dir = OUT / run_id
        (self.dir / "logs").mkdir(parents=True)
        self.cgroups = cgroups
        self.logs = 0
        self.failures = 0

    def log(self):
        self.logs += 1
        return self.dir / "logs" / f"{self.logs}.log"

    def write(self, row):
        with (self.dir / "measurements.jsonl").open("a") as rows:
            rows.write(json.dumps(row) + "\n")

    def progress(self, text):
        line = f"{datetime.now().strftime('%H:%M:%S')} {text}"
        print(line, flush=True)
        with (self.dir / "progress.log").open("a") as progress:
            progress.write(line + "\n")

    def measure(self, command, cwd, env, ready=None, limit=None):
        log = self.log()
        Path(log).write_text(f"$ {command}\n")
        process = Process(self.cgroups.new(), command, cwd, env, log)
        limit = limit or (START_LIMIT if ready else LIMIT)
        deadline = process.started + limit
        try:
            if ready:
                ok = wait_ready(process, ready, log, deadline)
            else:
                ok = process.exited(limit)
            seconds = time.monotonic() - process.started
            memory_peak, cpu_seconds = process.usage()
        finally:
            process.stop()
        return {"seconds": round(seconds, 4), "exit_code": process.status, "ok": ok, "timed_out": seconds >= limit,
                "memory_peak": memory_peak, "largest_process": process.largest,
                "cpu_seconds": round(cpu_seconds, 3), "log": str(Path(log).relative_to(self.dir))}

    def spawn(self, command, cwd, env):
        log = self.log()
        Path(log).write_text(f"$ {command}\n")
        return Process(self.cgroups.new(), command, cwd, env, log), log


class Bench:
    def __init__(self, run, repo, fs):
        self.run = run
        self.repo = repo
        self.fs = fs
        self.profile = REPOS[repo]
        self.root = Path(f"/bench/{fs}/rig/{repo}")
        self.main = self.root / "main"
        self.base = self.root / "base"
        self.home = self.root / "home"
        self.dataset = f"{POOL}/rig-{repo}"
        self.state = set()
        self.postgres_mode = None
        self.postgres_peak = 0
        self.base_check = None
        self.base_status = None
        self.worktrees = 0
        self.commit = None

    def env(self, extra=None):
        node = self.profile["node"]
        values = {
            "PATH": f"/opt/node-{node}/bin:{BASE_PATH}" if node else BASE_PATH,
            "HOME": str(self.home),
            "USER": "vagrant",
            "LOGNAME": "vagrant",
            "LANG": "C.UTF-8",
            "COREPACK_HOME": "/opt/corepack",
            "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
            "COREPACK_ENABLE_AUTO_PIN": "0",
            "RIG_ROOT": str(self.root),
        }
        values.update({key: value.format(home=self.home, root=self.root) for key, value in self.profile["env"].items()})
        values.update(extra or {})
        return values

    def bash(self, command, cwd=None, check=True):
        result = subprocess.run(["bash", "-c", command], cwd=cwd or self.base, env=self.env(), text=True,
                                capture_output=True)
        if check and result.returncode:
            raise RuntimeError(f"{command!r} exited {result.returncode}: {result.stderr.strip()[-2000:]}")
        return result

    def teardown(self):
        self.stop_postgres()
        for mount in reversed(output(["findmnt", "-rno", "TARGET"]).splitlines()):
            if mount.startswith(f"{self.root}/"):
                sudo("umount", mount)
        if self.fs == "zfs" and sh(["zfs", "list", self.dataset], check=False).returncode == 0:
            sudo("zfs", "destroy", "-R", self.dataset)
        sudo("rm", "-rf", str(self.root))

    def prepare(self):
        self.teardown()
        for path in (self.root, self.home, self.root / "tmp"):
            path.mkdir(parents=True)
        self.bash(f"git clone -q file://{MIRRORS}/{self.repo}.git {self.main}", cwd=self.root)
        missing = [commit for commit in self.profile["merge"]
                   if self.bash(f"git cat-file -e {commit}^{{commit}}", cwd=self.main, check=False).returncode]
        if missing:
            self.bash(f"git fetch -q origin {' '.join(missing)}", cwd=self.main)
        if self.fs == "zfs":
            sudo("zfs", "create", "-o", f"mountpoint={self.base}", self.dataset)
            sudo("chown", "vagrant:vagrant", str(self.base))
        self.bash(f"git worktree add -q -b rig-base {self.base} HEAD", cwd=self.main)
        self.commit = self.bash("git rev-parse HEAD").stdout.strip()
        self.write_env_files(self.base)

    def write_env_files(self, worktree):
        for name, content in self.profile.get("env_files", {}).items():
            (worktree / name).write_text(content)

    def env_files_script(self, worktree):
        return " && ".join(f"printf %s {shlex.quote(content)} > {shlex.quote(str(worktree / name))}"
                           for name, content in self.profile.get("env_files", {}).items()) or "true"

    def ensure(self, needs):
        for fact, task in (("installed", "install-warm"), ("built", "build")):
            if fact in needs and fact not in self.state:
                result = self.rep({"task": task, "strategy": None, "variant": "stock"}, "untimed")
                if fact not in self.state:
                    raise RuntimeError(f"{self.repo} {self.fs} untimed {task} failed, see {result['log']}")
                self.run.progress(f"{self.repo} {self.fs} untimed {task}: {result['seconds']:.1f} s")
        setup = self.profile.get("setup")
        if "setup" in needs and setup and "setup" not in self.state:
            wait_ports_free(setup["ports"])
            result = self.run.measure(setup["run"], self.base, self.env(), ready=setup["ready"])
            if not result["ok"]:
                raise RuntimeError(f"{self.repo} setup failed, see {result['log']}")
            self.state.add("setup")

    def needs(self, item):
        task = item["task"]
        needs = set(NEEDS.get(task, ("installed", "built")))
        if task in self.profile.get("setup", {}).get("for", ()):
            needs.add("setup")
        return needs

    def start_postgres(self, mode):
        if self.postgres_mode == mode:
            return
        self.stop_postgres()
        data = self.root / "pgdata"
        data.mkdir(exist_ok=True)
        postgres = self.profile["postgres"]
        sh(["docker", "run", "-d", "--name", POSTGRES_CONTAINER, "--user", f"{os.getuid()}:{os.getgid()}",
            "-v", "/etc/passwd:/etc/passwd:ro", "-v", f"{data}:/var/lib/postgresql/data",
            "-v", f"{self.base / postgres['dump']}:/docker-entrypoint-initdb.d/{Path(postgres['dump']).name}:ro",
            "-e", f"POSTGRES_DB={postgres['database']}", "-e", "POSTGRES_PASSWORD=postgres",
            "-p", "127.0.0.1:5432:5432", POSTGRES_IMAGE, *(PG_NOSYNC if mode == "pg-nosync" else ())])
        deadline = time.monotonic() + 300
        while sh(["pg_isready", "-q", "-h", "127.0.0.1"], check=False).returncode:
            if time.monotonic() > deadline:
                raise RuntimeError("Postgres didn't start within 300 s")
            time.sleep(0.5)
        self.postgres_mode = mode

    def stop_postgres(self):
        container = sh(["docker", "inspect", "-f", "{{.Id}}", POSTGRES_CONTAINER], check=False).stdout.strip()
        if not container:
            return
        peak = Path(f"/sys/fs/cgroup/system.slice/docker-{container}.scope/memory.peak")
        if peak.exists():
            self.postgres_peak = max(self.postgres_peak, int(peak.read_text()))
        sh(["docker", "rm", "-f", POSTGRES_CONTAINER])
        self.postgres_mode = None

    def run_item(self, item, probes):
        self.ensure(self.needs(item))
        postgres = self.profile.get("postgres")
        if postgres and item["task"] in postgres["for"]:
            self.start_postgres(item["variant"])
        if item["strategy"] and not probes.get(item["strategy"], {}).get(self.fs, True):
            self.record(item, 1, False, {"skipped": f"{item['strategy']} doesn't work on {self.fs}"})
            return
        reps = item["reps"]
        rep = 0 if item["warmup"] else 1
        while rep <= reps:
            result = self.rep(item, rep)
            self.record(item, rep, rep == 0, result)
            if rep == 1 and item["adaptive"] and result["ok"] and result["seconds"] < FAST_SECONDS:
                reps = FAST_REPS
            rep += 1

    def record(self, item, rep, warmup, result):
        row = {"run": self.run.id, "repo": self.repo, "fs": self.fs, "task": item["task"],
               "strategy": item["strategy"], "variant": item["variant"], "rep": rep, "warmup": warmup,
               "commit": self.commit, **result}
        self.run.write(row)
        if not result.get("ok") and "skipped" not in result:
            self.run.failures += 1
        seconds = f"{result['seconds']:.2f} s" if "seconds" in result else ""
        status = ("ok" if result.get("ok") else f"n/a: {result['skipped']}" if "skipped" in result
                  else f"FAIL {result.get('error') or result.get('log', '')}")
        self.run.progress(f"{self.repo} {self.fs} {item['task']} {item['strategy'] or ''} {item['variant']} "
                          f"rep {rep}{' (warm-up)' if warmup else ''}: {seconds} {status}")

    def rep(self, item, rep):
        task, variant = item["task"], item["variant"]
        if task == "worktree":
            return self.worktree(item["strategy"], first=rep == 1)
        spec = self.spec(task)
        fact = PROVIDES.get(task)
        self.state.discard(fact)
        tmp = self.root / "tmp" / str(rep)
        sudo("rm", "-rf", str(tmp))
        tmp.mkdir(parents=True)
        self.bash(spec.get("before", "true"), cwd=spec["cwd"])
        mounts = [self.base / out for out in spec.get("out", ())] if variant == "tmpfs-out" else []
        for mount in mounts:
            mount.mkdir(parents=True, exist_ok=True)
            sudo("mount", "-t", "tmpfs", "-o", f"uid={os.getuid()},gid={os.getgid()},mode=0755", "tmpfs", str(mount))
        sh("sync")
        if task in COLD:
            sudo("sh", "-c", "echo 3 > /proc/sys/vm/drop_caches")
        if spec.get("ready"):
            wait_ports_free(spec["ports"])
        helper = self.start_helper(spec)
        command = spec["run"] if variant != "eatmydata" else f"eatmydata bash -c {shlex.quote(spec['run'])}"
        context = {"load": os.getloadavg()[0], "pressure": pressure(), "started_at": now_iso()}
        try:
            result = self.run.measure(command, spec["cwd"], self.env({**spec.get("env", {}), "RIG_TMP": str(tmp)}),
                                      ready=spec.get("ready"))
        finally:
            if helper:
                helper.stop()
            for mount in mounts:
                sudo("umount", str(mount))
        result["ok"] = result["ok"] and bool(spec.get("ready") or result["exit_code"] in spec.get("ok", (0,)))
        if fact and result["ok"] and not mounts:
            self.state.add(fact)
        return {**context, **result}

    def spec(self, task):
        profile = self.profile
        if task == "clone":
            return {"run": f"git clone -q file://{MIRRORS}/{self.repo}.git $RIG_TMP/clone", "cwd": self.root}
        if task in ("install-cold", "install-warm"):
            deletes = " ".join(profile["deps"])
            if task == "install-cold":
                deletes += f" {PNPM_STORE_ON_OTHER_DEVICE} {self.home} && mkdir -p {self.home}"
            return {"run": profile["install"], "before": f"rm -rf {deletes}" if deletes else "true", "cwd": self.base}
        if task == "git-status":
            return {"run": "git status --porcelain", "cwd": self.base}
        if task == "merge":
            ours, theirs, *base = profile["merge"]
            merge_base = f" --merge-base={base[0]}" if base else ""
            return {"run": f"git merge-tree --write-tree --name-only{merge_base} {ours} {theirs}", "ok": (0, 1),
                    "cwd": self.main}
        return {**profile["tasks"][task], "cwd": self.base}

    def start_helper(self, spec):
        if "after" not in spec:
            return None
        helper_spec = self.profile["tasks"][spec["after"]]
        wait_ports_free(helper_spec["ports"])
        helper, log = self.run.spawn(helper_spec["run"], self.base, self.env())
        if not wait_ready(helper, helper_spec["ready"], log, time.monotonic() + START_LIMIT):
            helper.stop()
            raise RuntimeError(f"{self.repo} {spec['after']} didn't get ready for {spec['run']!r}")
        return helper

    def check(self, worktree):
        spec = self.profile["check"]
        self.bash(spec.get("before", "true"), cwd=worktree)
        return self.run.measure(spec["run"], worktree, self.env(spec.get("env")))

    def worktree(self, strategy, first):
        if self.base_check is None:
            self.base_check = self.check(self.base)
            self.base_status = self.bash("git status --porcelain").stdout
        self.worktrees += 1
        n = self.worktrees
        branch = f"rig-wt-{n}"
        wt = self.root / f"wt-{n}"
        layer = self.root / f"layer-{n}"
        register = f"git -C {self.main} worktree add -q --no-checkout -b {branch} {wt} {self.commit}"
        reset = f"git -C {wt} reset -q"
        clone = f"{self.dataset}-wt{n}"
        snapshot = f"{self.dataset}@wt{n}"
        if strategy == "plain":
            install = f" && cd {wt} && {self.profile['install']}" if self.profile["deps"] else ""
            command = (f"git -C {self.main} worktree add -q -b {branch} {wt} {self.commit} && "
                       f"{self.env_files_script(wt)}{install}")
        elif strategy == "reflink":
            entries = " ".join(shlex.quote(str(self.base / name)) for name in sorted(os.listdir(self.base))
                               if name != ".git")
            command = f"{register} && cp -a --reflink=always {entries} {wt}/ && {reset}"
        elif strategy == "overlay":
            command = (f"{register} && mkdir -p {layer}/upper {layer}/work && mv {wt}/.git {layer}/upper/.git && "
                       f"sudo -n mount -t overlay overlay -o lowerdir={self.base},upperdir={layer}/upper,"
                       f"workdir={layer}/work {wt} && {reset}")
        else:
            command = (f"{register} && mkdir -p {layer} && mv {wt}/.git {layer}/.git && rmdir {wt} && "
                       f"sudo -n zfs snapshot {snapshot} && sudo -n zfs clone -o mountpoint={wt} {snapshot} {clone} && "
                       f"mv {layer}/.git {wt}/.git && {reset}")
        sh("sync")
        context = {"load": os.getloadavg()[0], "pressure": pressure(), "started_at": now_iso()}
        result = self.run.measure(command, self.root, self.env())
        result["ok"] = result["exit_code"] == 0
        if first and result["ok"]:
            result.update(self.correctness(wt, branch))
        if strategy == "overlay":
            sudo("umount", str(wt), check=False)
        if strategy == "zfs-clone":
            sudo("zfs", "destroy", clone, check=False)
            sudo("zfs", "destroy", snapshot, check=False)
        sudo("rm", "-rf", str(wt), str(layer))
        self.bash(f"git worktree prune && git branch -D -q {branch}", cwd=self.main, check=False)
        return {**context, **result}

    def correctness(self, wt, branch):
        status = self.bash("git status --porcelain", cwd=wt, check=False).stdout
        head = self.bash("git rev-parse HEAD && git symbolic-ref --short HEAD", cwd=wt, check=False).stdout.split()
        check = self.check(wt)
        stale = self.bash(f"grep -rlFs -- {self.base} . | wc -l", cwd=wt, check=False).stdout.strip()
        head_ok = head == [self.commit, branch]
        extra = set(status.splitlines()) - set(self.base_status.splitlines())
        return {"git_clean": head_ok and not extra, "head_ok": head_ok, "git_status": status[:1000],
                "base_git_status": self.base_status[:1000], "check_seconds": check["seconds"], "check_exit_code": check["exit_code"],
                "base_check_exit_code": self.base_check["exit_code"], "check_log": check["log"],
                "check_ok": not check["timed_out"] and not self.base_check["timed_out"]
                and check["exit_code"] == self.base_check["exit_code"], "stale_paths": int(stale or 0),
                "check_memory_peak": check["memory_peak"], "check_largest_process": check["largest_process"],
                "check_cpu_seconds": check["cpu_seconds"]}


def probes():
    found = {"reflink": {}, "overlay": {}}
    for fs in FILESYSTEMS:
        probe = Path(f"/bench/{fs}/rig-probe")
        sudo("rm", "-rf", str(probe))
        for name in ("upper", "work", "merged"):
            (probe / name).mkdir(parents=True)
        if fs == "zfs":
            sudo("zfs", "create", "-o", f"mountpoint={probe}/lower", f"{POOL}/rig-probe")
            sudo("chown", "vagrant:vagrant", f"{probe}/lower")
        else:
            (probe / "lower").mkdir()
        (probe / "lower" / "file").write_bytes(os.urandom(1 << 20))
        found["reflink"][fs] = sh(["cp", "--reflink=always", probe / "lower" / "file", probe / "copy"],
                                  check=False).returncode == 0
        mounted = sudo("mount", "-t", "overlay", "overlay", "-o",
                       f"lowerdir={probe}/lower,upperdir={probe}/upper,workdir={probe}/work", f"{probe}/merged",
                       check=False).returncode == 0
        if mounted:
            (probe / "merged" / "new").write_text("x")
            sudo("umount", f"{probe}/merged")
        found["overlay"][fs] = mounted and (probe / "upper" / "new").exists()
        if fs == "zfs":
            sudo("zfs", "destroy", f"{POOL}/rig-probe")
        sudo("rm", "-rf", str(probe))
    return found


def prerequisites():
    missing = [tool for tool in ("git", "docker", "psql", "pg_isready", "java", "eatmydata", "xvfb-run", "zfs",
                                 "systemd-run") if not shutil.which(tool)]
    missing += [f"/opt/node-{major}" for major in (20, 22, 24) if not Path(f"/opt/node-{major}/bin/node").exists()]
    missing += [f"/bench/{fs} mount" for fs in FILESYSTEMS
                if sh(["findmnt", "-n", f"/bench/{fs}"], check=False).returncode]
    if sh(["sudo", "-n", "true"], check=False).returncode:
        missing.append("passwordless sudo")
    if sh(["docker", "info"], check=False).returncode:
        missing.append("docker access for this user (rig/setup.sh, then log in again)")
    if missing:
        sys.exit("missing prerequisites: " + ", ".join(missing))


def quiet_apt():
    sudo("systemctl", "stop", "apt-daily.timer", "apt-daily-upgrade.timer")
    started = time.monotonic()
    while (sh(["pgrep", "-x", "apt|apt-get|dpkg"], check=False).returncode == 0
           or sh(["systemctl", "is-active", "-q", "apt-daily.service", "apt-daily-upgrade.service"],
                 check=False).returncode == 0):
        if time.monotonic() - started > APT_WAIT:
            sys.exit(f"apt still running after {APT_WAIT} s")
        time.sleep(5)
    return {"timers_stopped": ["apt-daily.timer", "apt-daily-upgrade.timer"],
            "waited_for_apt_s": round(time.monotonic() - started, 1)}


def environment(args, run_id, apt, found_probes):
    memory = Path("/proc/meminfo").read_text().split()[1]
    tools = {
        **{f"node{major}": output([f"/opt/node-{major}/bin/node", "--version"]) for major in (20, 22, 24)},
        "pnpm": sorted(os.listdir("/opt/corepack/v1/pnpm")),
        "yarn": sorted(os.listdir("/opt/corepack/v1/yarn")),
        "java": output("java -version 2>&1 | head -n 1"),
        "docker": output(["docker", "--version"]),
        "psql": output(["psql", "--version"]),
        "git": output(["git", "--version"]),
        "zfs": output("zfs version | head -n 1"),
        "postgres_image": output(["docker", "image", "inspect", "-f", "{{index .RepoDigests 0}}", POSTGRES_IMAGE]),
        "lakebed": LAKEBED,
    }
    return {
        "run": run_id,
        "args": vars(args),
        "rig_commit": args.rig_commit,
        "cpu": output("lscpu | sed -n 's/^Model name: *//p'"),
        "cpus": os.cpu_count(),
        "memory_kb": int(memory),
        "kernel": os.uname().release,
        "os": output(". /etc/os-release && echo $PRETTY_NAME"),
        "mounts": {fs: output(["findmnt", "-no", "SOURCE,FSTYPE,OPTIONS", f"/bench/{fs}"]) for fs in FILESYSTEMS},
        "xfs_info": output(["xfs_info", "/bench/xfs"]),
        "zpool": output(["zpool", "get", "-H", "-o", "property,value", "ashift,feature@block_cloning", POOL]),
        "zfs": output(["zfs", "get", "-H", "-o", "property,value", "recordsize,compression,atime,sync", POOL]),
        "tools": tools,
        "probes": found_probes,
        "mirrors": {repo: output(["git", "-C", f"{MIRRORS}/{repo}.git", "rev-parse", "HEAD"]) for repo in REPO_ORDER},
        "apt": apt,
        "started_at": now_iso(),
    }


def copy_out(run):
    if not CHECKOUT.exists():
        run.progress(f"not copied: {CHECKOUT} isn't mounted, the results stay in {run.dir}")
        return
    COPY_TO.mkdir(parents=True, exist_ok=True)
    shutil.copytree(run.dir, COPY_TO / run.id, dirs_exist_ok=True)
    run.progress(f"copied to {COPY_TO / run.id}")


def measure_all(args, items, run_id):
    prerequisites()
    ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    run = Run(run_id, Cgroups())
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    started = time.monotonic()
    env_path = run.dir / "env.json"
    env = {}
    try:
        apt = quiet_apt()
        found_probes = probes()
        env = environment(args, run_id, apt, found_probes)
        env_path.write_text(json.dumps(env, indent=2) + "\n")
        run.progress(f"run {run_id}: {len(items)} planned measurements, probes {found_probes}")
        groups = {}
        for item in items:
            groups.setdefault((item["repo"], item["fs"]), []).append(item)
        for (repo, fs), group in groups.items():
            bench = Bench(run, repo, fs)
            run.progress(f"{repo} {fs}: prepare")
            try:
                bench.prepare()
                for item in group:
                    try:
                        bench.run_item(item, found_probes)
                    except (RuntimeError, subprocess.CalledProcessError) as error:
                        stderr = getattr(error, "stderr", None)
                        bench.record(item, 1, False, {"ok": False, "error": f"{error}{': ' + stderr if stderr else ''}"[-2000:]})
            finally:
                run.progress(f"{repo} {fs}: disk used " + output(["df", "--output=target,used,avail", "-h", "/", f"/bench/{fs}"]).replace("\n", "; "))
                bench.teardown()
                if bench.postgres_peak:
                    run.write({"run": run_id, "repo": repo, "fs": fs, "task": "postgres", "strategy": None,
                               "variant": "container", "memory_peak": bench.postgres_peak})
    finally:
        run.cgroups.kill_all()
        env.update({"finished_at": now_iso(), "wall_seconds": round(time.monotonic() - started, 1),
                    "failures": run.failures})
        env_path.write_text(json.dumps(env, indent=2) + "\n")
        try:
            import report
            report.write(run.dir)
        finally:
            copy_out(run)
    run.progress(f"done in {env['wall_seconds'] / 60:.1f} min, {run.failures} failed")


def main():
    parser = argparse.ArgumentParser(description="Time the benchmark repos' tasks inside the test VM.")
    split = lambda text: text.split(",")
    parser.add_argument("--list", action="store_true", help="print the planned measurements and exit")
    parser.add_argument("--repo", type=split)
    parser.add_argument("--fs", type=split)
    parser.add_argument("--task", type=split)
    parser.add_argument("--variant", type=split)
    parser.add_argument("--reps", type=int)
    parser.add_argument("--quick", action="store_true", help=f"{', '.join(QUICK_REPOS)} only, one rep, no warm-up")
    parser.add_argument("--rig-commit", help="the TourikOS commit, recorded in env.json (git can't read /vagrant)")
    args = parser.parse_args()
    for name, allowed in (("repo", REPO_ORDER), ("fs", FILESYSTEMS), ("task", TASKS), ("variant", VARIANTS)):
        unknown = set(getattr(args, name) or ()) - set(allowed)
        if unknown:
            parser.error(f"unknown --{name} {', '.join(sorted(unknown))}; choose from {', '.join(allowed)}")
    items = plan(args)
    if args.list:
        print("\n".join(map(describe, items)))
        return
    if "RIG_RUN_ID" not in os.environ:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + ("-quick" if args.quick else "")
        command = ["systemd-run", "--user", "--scope", "--quiet", "--collect", "-p", "Delegate=yes",
                   f"--unit=rig-{run_id}", "--", sys.executable, *sys.argv]
        os.execvpe("systemd-run", command, {**os.environ, "RIG_RUN_ID": run_id})
    measure_all(args, items, os.environ["RIG_RUN_ID"])


if __name__ == "__main__":
    main()
