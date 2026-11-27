#!/usr/bin/env python3
import json
import os
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit

from run import check_url

READY_LIMIT = 300
WORLD_LIMIT = 600
POLL = 0.1


def fetch(url, *, as_root=False):
    prefix = ["sudo", "-n"] if as_root else []
    done = subprocess.run([*prefix, "curl", "-q", "-sS", "--noproxy", "*", "--proto", "=http,https",
                           "--globoff", "--path-as-is", "--http1.1", "--max-time", "60", "-o", "/dev/null",
                           "-w", "%{time_total} %{http_code}", "--", url],
                          check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    seconds, status = done.stdout.split()
    return float(seconds), int(status)


def micros(seconds):
    return round(seconds * 1e6)


def page_of(spec):
    return urlsplit(next(check["url"] for check in spec["ready"] if "url" in check))


def inside(spec):
    server = subprocess.Popen(["bash", "-c", spec["run"]], stdin=subprocess.DEVNULL, stdout=sys.stderr,
                              start_new_session=True)
    try:
        deadline = time.monotonic() + READY_LIMIT
        pending = list(spec["ready"])
        while pending:
            if server.poll() is not None or time.monotonic() > deadline:
                sys.exit(f"the server didn't get ready: {spec['run']}")
            if check_url(pending[0], 60):
                pending.pop(0)
            else:
                time.sleep(POLL)
        started = time.monotonic()
        done = subprocess.run(["tourikos-preview", str(spec["port"])], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True)
        seconds = time.monotonic() - started
        sys.stderr.write(done.stdout + done.stderr)
        if done.returncode:
            sys.exit(f"tourikos-preview {spec['port']} exited {done.returncode}")
        print(f"rig-preview command {micros(seconds)} {done.stdout.splitlines()[0]}", flush=True)
        if sys.stdin.readline().strip() != "fetched":
            sys.exit("the driver outside the world ended before it fetched the page")
        page = page_of(spec)
        seconds, status = fetch(f"http://127.0.0.1:{spec['port']}{page.path}")
        print(f"rig-preview inside {micros(seconds)} {status}", flush=True)
    finally:
        os.killpg(server.pid, signal.SIGKILL)


def outside(spec):
    # tourikos-world binds its world to the unit that starts it, and the rig's own cgroup is no unit
    world = subprocess.Popen(
        ["systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect", "--expand-environment=no",
         "-p", f"RuntimeMaxSec={WORLD_LIMIT}", f"--working-directory={os.getcwd()}",
         *(f"--setenv={name}={value}" for name, value in os.environ.items()),
         "tourikos-world", sys.executable, __file__, "inside", json.dumps(spec)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    for line in world.stdout:
        print(line, end="", flush=True)
        if line.startswith("rig-preview command "):
            url = line.split()[3]
            seconds, status = fetch(url.rstrip("/") + page_of(spec).path,
                                    as_root=urlsplit(url).hostname != "127.0.0.1")
            print(f"rig-preview first {micros(seconds)} {status}", flush=True)
            world.stdin.write("fetched\n")
            world.stdin.flush()
    return world.wait()


if __name__ == "__main__":
    if sys.argv[1] == "inside":
        inside(json.loads(sys.argv[2]))
    else:
        sys.exit(outside(json.loads(sys.argv[1])))
