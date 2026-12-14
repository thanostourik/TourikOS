import collections
import fcntl
import itertools
import json
import os
import re
import select
import shlex
import signal
import socket
import subprocess
import sys
import time

JOBS = os.path.expanduser("~/.local/state/tourikos/jobs")
WORLDS = "/tmp/tourikos-worlds"
FOLDER = os.path.join(JOBS, os.environ.get("TOURIKOS_WORLD_ID") or "host")
NAME = re.compile(r"(?!\d+$)[A-Za-z0-9][A-Za-z0-9._-]*")
POLL = 0.01
GROWING_PAUSES = (POLL, 0.02, 0.04, 0.05)
STOP_SECONDS = 5
GROUP_GONE_SECONDS = 0.5
LAST_TRY_SECONDS = 1
TAIL_LINES = 20
JOB_USAGE = """usage: tourikos-job start [--name <name>] -- <command> [args...]
       tourikos-job start <name>       start [run.<name>] of the repo profile and wait until it is ready
       tourikos-job list
       tourikos-job stop <id or name>"""
WAIT_USAGE = """usage: tourikos-wait [--timeout <seconds>] [--job <id or name>] <condition>
conditions:
  port <number>         something accepts connections on 127.0.0.1:<number>
  url <url>             the URL answers with a status under 400
  file <path>           the path exists
  text <regex> <file>   a line of the file matches the Python regex
  exit <pid>            the process is gone
  job <id or name>      the job ended
  -- <command> [args]   the command exits 0
--timeout: give up after this many seconds (default 60)
--job: give up the moment this job ends, and print the end of its log
exit codes: 0 the condition holds, 1 it didn't hold, 2 usage error"""


Try = collections.namedtuple("Try", "pid ended output")


class Usage(Exception):
    pass


class Failure(Exception):
    pass


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def job_path(number, kind):
    return os.path.join(FOLDER, f"{number}.{kind}")


def read(number):
    with open(job_path(number, "json"), encoding="utf-8") as file:
        return json.load(file)


def save(job):
    path = job_path(job["id"], "json")
    with open(path + ".tmp", "w", encoding="utf-8") as file:
        json.dump(job, file)
        file.write("\n")
    os.replace(path + ".tmp", path)


def jobs():
    try:
        entries = os.listdir(FOLDER)
    except FileNotFoundError:
        return []
    return [read(number) for number in sorted(int(entry[:-5]) for entry in entries if entry.endswith(".json"))]


def find(key):
    matches = [job for job in jobs() if key in (str(job["id"]), job["name"])]
    if not matches:
        raise Failure(f"no job {key}; tourikos-job list shows the jobs")
    return matches[-1]


def label(job):
    return f"job {job['id']} ({job['name']})" if job["name"] else f"job {job['id']}"


def started_at(pid):
    with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as file:
        return int(file.read().rsplit(")", 1)[1].split()[19])


# pid_start tells the job from a later process that got its pid, after a reboot or a killed supervisor
def running(job):
    try:
        return ("exit_code" not in job and os.getsid(job["pid"]) == job["pid"]
                and started_at(job["pid"]) == job["pid_start"])
    except (ProcessLookupError, FileNotFoundError):
        return False


def watch(pid):
    try:
        return os.pidfd_open(pid)
    except ProcessLookupError:
        return None


def gone(watched):
    return watched is None or bool(select.select([watched], [], [], 0)[0])


def exit_code(job):
    deadline = time.monotonic() + 1
    while "exit_code" not in job and time.monotonic() < deadline:
        time.sleep(0.002)
        job = read(job["id"])
    return job.get("exit_code", "unknown")


def remove_ended_worlds():
    try:
        worlds = os.listdir(JOBS)
    except FileNotFoundError:
        return
    for world in worlds:
        if world != "host" and not os.path.exists(os.path.join(WORLDS, world)):
            import shutil
            shutil.rmtree(os.path.join(JOBS, world), ignore_errors=True)


# The processes of a group that can still hold a port: a zombie holds nothing
def alive_in_group(group):
    alive = 0
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                with open(f"/proc/{entry}/stat", encoding="utf-8", errors="replace") as file:
                    state, _, member_of = file.read().rsplit(")", 1)[1].split()[:3]
            except (FileNotFoundError, ProcessLookupError):
                continue
            alive += state not in "ZX" and int(member_of) == group
    return alive


def close_inherited(keep):
    for fd in map(int, os.listdir("/proc/self/fd")):
        if fd > 2 and fd != keep:
            # listdir's own descriptor has already closed by the time we reach it.
            os.closerange(fd, fd + 1)


def supervise(number, name, command, shown, cwd, log, report):
    os.setsid()
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    os.dup2(log, 1)
    os.dup2(log, 2)
    close_inherited(report)
    try:
        process = subprocess.Popen(command, cwd=cwd, start_new_session=True)
    except OSError as error:
        os.write(report, json.dumps({"error": error.strerror}).encode())
        os._exit(1)
    job = {"id": number, "name": name, "pid": process.pid, "pid_start": started_at(process.pid), "command": shown,
           "cwd": cwd, "started": now()}
    save(job)
    # a Codex thread's world stays while this file names a process of it
    marker = os.path.join(FOLDER, f"{process.pid}.running")
    open(marker, "w").close()
    os.write(report, json.dumps(job).encode())
    os.close(report)
    # WNOWAIT leaves the ended job unreaped, so its pid can't go to another process before killpg
    os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    # the job stays unreaped, and so running, until its group is gone and the ports it held are free
    deadline = time.monotonic() + GROUP_GONE_SECONDS
    while alive_in_group(process.pid) and time.monotonic() < deadline:
        time.sleep(0.002)
    code = process.wait()
    os.unlink(marker)
    save(dict(job, exit_code=code if code >= 0 else 128 - code, ended=now()))
    os._exit(0)


def stop_named(name):
    for job in jobs():
        if name and job["name"] == name and running(job):
            print(f"{label(job)} stopped, exit code {stop(job)}", flush=True)


# before runs once the older job of this name is stopped
def start(name, command, shown, cwd, before=lambda: None):
    os.makedirs(FOLDER, exist_ok=True)
    # two starts of one name at once would each miss the other's job
    with open(os.path.join(FOLDER, "lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        stop_named(name)
        before()
        number = max((int(entry[:-4]) for entry in os.listdir(FOLDER) if entry.endswith(".log")), default=0)
        while True:
            number += 1
            try:
                log = os.open(job_path(number, "log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL, 0o644)
                break
            except FileExistsError:
                pass
        reader, report = os.pipe()
        if os.fork() == 0:
            try:
                supervise(number, name, command, shown, cwd, log, report)
            except Exception:
                sys.excepthook(*sys.exc_info())
            finally:
                os._exit(1)
        os.close(report)
        os.close(log)
        with os.fdopen(reader, encoding="utf-8") as pipe:
            answer = pipe.read()
    if not answer:
        raise Failure(f"can't start {shown}; see {job_path(number, 'log')}")
    job = json.loads(answer)
    if "error" in job:
        os.unlink(job_path(number, "log"))
        raise Failure(f"can't start {shown}: {job['error']}")
    print(f"{label(job)}: pid {job['pid']}, log {job_path(number, 'log')}", flush=True)
    return job


def stop(job):
    try:
        if running(job):
            watched = os.pidfd_open(job["pid"])
            os.killpg(job["pid"], signal.SIGTERM)
            if not select.select([watched], [], [], STOP_SECONDS)[0]:
                os.killpg(job["pid"], signal.SIGKILL)
                select.select([watched], [], [])
    except ProcessLookupError:
        pass
    return exit_code(job)


def start_from_profile(name):
    import tomllib
    git = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"],
                         capture_output=True, text=True)
    if git.returncode:
        raise Failure(f"{os.getcwd()} is not in a git worktree, so it has no profile; "
                      f"to start a command, write: tourikos-job start --name {name} -- <command>")
    common, top = git.stdout.splitlines()
    path = os.path.join(common, "tourikos", "profile.toml")
    try:
        with open(path, "rb") as file:
            runs = tomllib.load(file).get("run", {})
    except FileNotFoundError:
        runs = {}
    except tomllib.TOMLDecodeError as error:
        raise Failure(f"{path}: {error}")
    entry = runs.get(name)
    if not isinstance(entry, dict):
        others = f"it has: {', '.join(runs)}" if runs else "it has no run entry"
        raise Failure(f"{path} has no [run.{name}]; {others}. "
                      f"To start a command, write: tourikos-job start --name {name} -- <command>")
    command, ready = entry.get("command"), entry.get("ready", "")
    if not isinstance(command, str) or not isinstance(ready, str):
        raise Failure(f"{path}: [run.{name}] needs command, a string, and its ready is a string when given")
    if not ready:
        start(name, ["bash", "-c", command], command, top)
        return 0
    os.chdir(top)
    try:
        words, probe, timeout, job_key = wait_arguments(shlex.split(ready))
        ready_condition = condition(words, probe)
    except (Usage, ValueError) as error:
        raise Failure(f"ready of [run.{name}] in {path} is no tourikos-wait condition: {error}")

    def not_up_yet():
        if words[:1] == ["port"] and ready_condition.poll():
            raise Failure(f"port {words[1]} is open before the start, so it can't show that [run.{name}] is up; "
                          "stop what listens there first (tourikos-job list shows the jobs)")
        if words[:1] == ["url"] and one_try(ready_condition, time.monotonic() + LAST_TRY_SECONDS):
            raise Failure(f"{words[1]} answers before the start, so it can't show that [run.{name}] is up; "
                          "stop what serves it first (tourikos-job list shows the jobs)")

    job = start(name, ["bash", "-c", command], command, top, not_up_yet)
    return wait_for(ready_condition, timeout, job if job_key is None else find(job_key))


def list_jobs():
    rows = []
    for job in jobs():
        state = "running" if running(job) else "ended"
        code = job.get("exit_code", "-" if state == "running" else "unknown")
        rows.append((str(job["id"]), job["name"] or "-", state, str(code), job_path(job["id"], "log")))
    if not rows:
        print("no jobs")
        return
    rows.insert(0, ("ID", "NAME", "STATE", "EXIT", "LOG"))
    widths = [max(len(row[column]) for row in rows) for column in range(4)]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)), row[4], sep="  ")


def job_command(args):
    remove_ended_worlds()
    if args == ["list"]:
        list_jobs()
        return 0
    if args[:1] == ["stop"] and len(args) == 2:
        job = find(args[1])
        was_running = running(job)
        code = stop(job)
        print(f"{label(job)} {'stopped' if was_running else 'had ended already'}, exit code {code}")
        return 0
    if args[:1] != ["start"]:
        raise Usage("")
    words, command = args[1:], None
    if "--" in words:
        words, command = words[:words.index("--")], words[words.index("--") + 1:]
    if words[:1] == ["--name"]:
        words = words[1:]
    if len(words) > 1 or command == [] or not (words or command):
        raise Usage("")
    name = words[0] if words else None
    if name and not NAME.fullmatch(name):
        raise Usage(f"a name is letters, digits, '.', '_', and '-', and not only digits: {name}")
    if command:
        start(name, command, shlex.join(command), os.getcwd())
        return 0
    return start_from_profile(name)


def log_tail(job):
    path = job_path(job["id"], "log")
    with open(path, "rb") as file:
        file.seek(max(os.path.getsize(path) - 65536, 0))
        lines = file.read().decode(errors="replace").splitlines()[-TAIL_LINES:]
    return "\n".join([f"last lines of {path}:" if lines else f"{path} is empty", *lines])


def number_in(word, what, low, high):
    if not word.isdigit() or not low <= int(word) <= high:
        raise Usage(f"{what} is a number from {low} to {high}: {word}")
    return int(word)


# poll gives the text of a condition that holds, or None, and doesn't wait.
# watched is a descriptor that turns readable when the answer may have changed.
class Condition:
    trying = False

    def __init__(self, poll, missing, watched=None):
        self.poll, self.missing, self.watched = poll, missing, watched

    def give_up(self):
        return None


# A condition that takes time to try. Each try is a child process that leads its own process group.
# answer turns the child's exit code and output into the text of a condition that holds, or None.
class Tries:
    def __init__(self, start, answer, missing):
        self.start, self.answer, self.missing, self.current = start, answer, missing, None

    @property
    def trying(self):
        return self.current is not None

    @property
    def watched(self):
        return self.current and self.current.ended

    def poll(self):
        if self.current is None:
            self.current = self.start()
        elif gone(self.current.ended):
            return self.give_up()

    # the answer of a try that has finished; a try that still runs is killed with its group
    def give_up(self):
        if self.current is None:
            return None
        pid, ended, output = self.current
        self.current = None
        if not gone(ended):
            os.killpg(pid, signal.SIGKILL)
        os.close(ended)
        text = ""
        if output is not None:
            with os.fdopen(output, encoding="utf-8", errors="replace") as pipe:
                text = pipe.read()
        return self.answer(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), text)


def port_condition(word):
    port = number_in(word, "a port", 1, 65535)

    def poll():
        with socket.socket() as connection:
            connection.settimeout(1)
            if connection.connect_ex(("127.0.0.1", port)) == 0:
                return f"port {port} is open"

    return Condition(poll, f"port {port} didn't open")


def url_condition(url):
    import ctypes
    import urllib.request
    from http.client import HTTPException
    if not url.startswith(("http://", "https://")):
        raise Usage(f"a URL starts with http:// or https://: {url}")
    try:
        url.encode("ascii")
        urllib.parse.urlsplit(url)
    except ValueError as error:
        raise Usage(f"{url} is no URL: {error}")
    opener = urllib.request.build_opener()
    libc = ctypes.CDLL(None)

    def start():
        reader, output = os.pipe()
        waiter = os.getpid()
        pid = os.fork()
        if pid == 0:
            code = 1
            try:
                # prctl(PR_SET_PDEATHSIG): the request ends with the wait, also when the wait is killed.
                # No inherited descriptor stays open: one of them may hold the lock of tourikos-job start.
                libc.prctl(1, signal.SIGKILL)
                if os.getppid() != waiter:
                    os._exit(1)
                close_inherited(output)
                with opener.open(url) as response:
                    os.write(output, str(response.status).encode())
                code = 0
            except (OSError, HTTPException):
                pass
            except Exception as error:
                os.write(output, repr(error).encode())
                code = 2
            finally:
                os._exit(code)
        os.close(output)
        os.setpgid(pid, 0)
        return Try(pid, os.pidfd_open(pid), reader)

    # a request that can't be made fails the same way at every try: it ends the wait
    def answer(code, text):
        if code == 2:
            raise Failure(f"can't request {url}: {text}")
        return f"{url} answered {text}" if code == 0 else None

    return Tries(start, answer, f"{url} didn't answer with a status under 400")


def file_condition(path):
    return Condition(lambda: f"{path} exists" if os.path.exists(path) else None, f"{path} didn't appear")


def text_condition(regex, path):
    try:
        pattern = re.compile(regex)
    except re.error as error:
        raise Usage(f"{regex} is no Python regex: {error}")
    seen = {"inode": None, "offset": 0, "rest": b""}

    def poll():
        try:
            file = open(path, "rb")
        except OSError:
            return None
        with file:
            status = os.fstat(file.fileno())
            if status.st_ino != seen["inode"] or status.st_size < seen["offset"]:
                seen.update(inode=status.st_ino, offset=0, rest=b"")
            file.seek(seen["offset"])
            data = file.read()
        if not data:
            return None
        lines = (seen["rest"] + data).split(b"\n")
        seen.update(offset=seen["offset"] + len(data), rest=lines[-1])
        for line in lines:
            line = line.decode(errors="replace")
            if pattern.search(line):
                return f"{path} has the line {line.strip()[:200]!r}"

    return Condition(poll, f"no line of {path} matched {regex}")


def exit_condition(word):
    pid = number_in(word, "a pid", 1, 2**22)
    watched = watch(pid)
    return Condition(lambda: f"process {pid} is gone" if gone(watched) else None, f"process {pid} didn't end", watched)


# The job is found at the first poll: a [run] entry's ready is read before the job it names starts
class JobEnd(Condition):
    def __init__(self, key):
        self.key, self.job, self.watched, self.missing = key, None, None, f"job {key} didn't end"

    def poll(self):
        if self.job is None:
            self.job = find(self.key)
            self.watched = watch(self.job["pid"]) if running(self.job) else None
            self.missing = f"{label(self.job)} didn't end"
        if gone(self.watched):
            return f"{label(self.job)} ended with exit code {exit_code(self.job)}"


def command_condition(command):
    import shutil
    shown = shlex.join(command)
    if shutil.which(command[0]) is None:
        raise Usage(f"can't run {shown}: there is no command {command[0]}")

    def start():
        try:
            null = [(os.POSIX_SPAWN_OPEN, fd, os.devnull, os.O_RDWR, 0) for fd in (0, 1, 2)]
            # Python ignores SIGPIPE, and a spawned command would inherit that
            pid = os.posix_spawnp(command[0], command, os.environ, setpgroup=0, file_actions=null,
                                  setsigdef=(signal.SIGPIPE, signal.SIGXFSZ))
        except OSError as error:
            raise Failure(f"can't run {shown}: {error.strerror}")
        return Try(pid, os.pidfd_open(pid), None)

    return Tries(start, lambda code, text: f"{shown} exited 0" if code == 0 else None, f"{shown} didn't exit 0")


CONDITIONS = {"port": (port_condition, 1), "url": (url_condition, 1), "file": (file_condition, 1),
              "text": (text_condition, 2), "exit": (exit_condition, 1), "job": (JobEnd, 1)}


def condition(words, command):
    if command is not None:
        if words or not command:
            raise Usage("a command condition is: -- <command> [args]")
        return command_condition(command)
    if not words:
        raise Usage("")
    make, operands = CONDITIONS.get(words[0], (None, None))
    if operands != len(words) - 1:
        raise Usage(f"no condition is: {shlex.join(words)}")
    return make(*words[1:])


def wait_arguments(args):
    options = {"--timeout": "60", "--job": None}
    command = None
    if "--" in args:
        args, command = args[:args.index("--")], args[args.index("--") + 1:]
    words = []
    args = list(args)
    while args:
        word = args.pop(0)
        option, equals, value = word.partition("=")
        if option not in options:
            words.append(word)
        elif equals or args:
            options[option] = value if equals else args.pop(0)
        else:
            raise Usage(f"{option} needs a value")
    try:
        timeout = float(options["--timeout"])
    except ValueError:
        timeout = -1
    if not timeout >= 0:
        raise Usage(f"--timeout is a number of seconds, 0 or more: {options['--timeout']}")
    return words, command, timeout, options["--job"]


def one_try(condition, until):
    held = condition.poll()
    while not held and condition.trying:
        left = until - time.monotonic()
        if left <= 0:
            break
        select.select([condition.watched], [], [], left)
        held = condition.poll()
    return held or condition.give_up()


def wait_for(condition, timeout, job):
    started = time.monotonic()
    deadline = started + timeout
    job_watched = watch(job["pid"]) if job and running(job) else None
    pauses = itertools.chain(GROWING_PAUSES, itertools.repeat(GROWING_PAUSES[-1]))
    while True:
        if job is not None and gone(job_watched):
            # after the job ended, one last try shows whether the condition held anyway
            last = max(min(deadline, time.monotonic() + LAST_TRY_SECONDS), started + POLL)
            held = condition.give_up() or one_try(condition, last)
            if held:
                return held_after(held, started)
            return failed(f"{condition.missing}: {label(job)} ended with exit code {exit_code(job)} "
                          f"after {time.monotonic() - started:.1f} s", job)
        held = condition.poll()
        now = time.monotonic()
        # a try that runs gets POLL at least: with --timeout 0 it is the only one
        until = max(deadline, started + POLL) if condition.trying else deadline
        if held or now >= until:
            held = held or condition.give_up()
            if held:
                return held_after(held, started)
            return failed(f"{condition.missing} within {timeout:g} s", job)
        watching = [item for item in (condition.watched, job_watched) if item is not None]
        select.select(watching, [], [], until - now if condition.watched is not None else min(next(pauses), until - now))


def held_after(held, started):
    print(f"{held} after {time.monotonic() - started:.1f} s")
    return 0


def failed(failure, job):
    print(failure, file=sys.stderr)
    if job:
        print(log_tail(job), file=sys.stderr)
    return 1


def wait(args):
    words, command, timeout, job_key = wait_arguments(args)
    job = find(job_key) if job_key is not None else None
    return wait_for(condition(words, command), timeout, job)


def main():
    program, args = sys.argv[1], sys.argv[2:]
    usage = JOB_USAGE if program == "job" else WAIT_USAGE
    if args in (["--help"], ["-h"]):
        print(usage)
        return 0
    try:
        return job_command(args) if program == "job" else wait(args)
    except Usage as error:
        print(f"tourikos-{program}: {error}\n{usage}" if str(error) else usage, file=sys.stderr)
        return 2
    except Failure as error:
        print(f"tourikos-{program}: {error}", file=sys.stderr)
        return 1


sys.exit(main())
