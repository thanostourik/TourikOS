#!/usr/bin/env python3
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

COMPOSE = Path(__file__).resolve().parent / "stack" / "compose.yaml"
PROJECT = "rig-stack"
WORLD_LIMIT = 600
READY_LIMIT = 120
POLL = 0.05


def say(name, value):
    print(f"rig-stack {name} {value}", flush=True)


def run(*command, **kwargs):
    return subprocess.run(command, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True, **kwargs).stdout


def free_port(address):
    with socket.socket() as probe:
        probe.bind((address, 0))
        return probe.getsockname()[1]


def page(url):
    done = subprocess.run(["curl", "-s", "-m", "1", url], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else None


def wait_page(url, wanted):
    deadline = time.monotonic() + READY_LIMIT
    while page(url) != wanted:
        if time.monotonic() > deadline:
            sys.exit(f"{url} didn't serve {wanted}")
        time.sleep(POLL)


def timed(name, action):
    started = time.monotonic()
    result = action()
    say(f"{name}_seconds", round(time.monotonic() - started, 4))
    return result


def inside(spec):
    image = spec["image"]
    gateway = run("docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}").strip()
    port, stub_port = free_port("127.0.0.1"), free_port(gateway)
    env = {**os.environ, "RIG_STACK_IMAGE": image, "RIG_STACK_GATEWAY": gateway, "RIG_STACK_PORT": str(port),
           "RIG_STACK_STUB": str(stub_port)}
    compose = ["docker", "compose", "-p", PROJECT, "-f", str(COMPOSE)]
    stub_dir = tempfile.mkdtemp()
    Path(stub_dir, "index.html").write_text("rig-stack-stub")
    stub = subprocess.Popen([sys.executable, "-m", "http.server", "--bind", gateway, "--directory", stub_dir,
                             str(stub_port)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    started = time.monotonic()
    try:
        def up():
            run(*compose, "up", "-d", env=env)
            wait_page(f"http://localhost:{port}/", "rig-stack-web")
            wait_page(f"http://{gateway}:{port}/", "rig-stack-web")
        timed("up", up)

        def callback():
            wait_page(f"http://{gateway}:{stub_port}/", "rig-stack-stub")
            answer = run(*compose, "--profile", "caller", "run", "--rm", "-T", "caller", env=env)
            if answer != "rig-stack-stub" * 2:
                sys.exit(f"the container's calls to the stub on {gateway}:{stub_port} got {answer!r}")
        timed("callback", callback)

        def random_port():
            container = run("docker", "run", "-d", "-p", "80", image, "sh", "-c",
                            'while true; do printf "HTTP/1.0 200 OK\\r\\n\\r\\nrig-stack-random" | nc -l -p 80; done').strip()
            try:
                published = run("docker", "port", container, "80/tcp").splitlines()[0].rsplit(":", 1)[1]
                wait_page(f"http://localhost:{published}/", "rig-stack-random")
            finally:
                run("docker", "rm", "-f", container)
        timed("random", random_port)
        timed("down", lambda: run(*compose, "down", "-t", "1", env=env))
        say("total_seconds", round(time.monotonic() - started, 4))
    finally:
        stub.kill()
        subprocess.run([*compose, "down", "-t", "0"], env=env, stdin=subprocess.DEVNULL, capture_output=True)


def in_world(command, **kwargs):
    # tourikos-world binds its world to the unit that starts it, and the rig's own cgroup is no unit
    return subprocess.run(
        ["systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect", "--expand-environment=no",
         "-p", f"RuntimeMaxSec={WORLD_LIMIT}", f"--working-directory={os.getcwd()}",
         *(f"--setenv={name}={value}" for name, value in os.environ.items()), "tourikos-world", *command], **kwargs)


def outside(spec):
    if not spec["world"]:
        inside(spec)
        return 0
    image = subprocess.Popen(["docker", "save", spec["image"]], stdout=subprocess.PIPE)
    loaded = in_world(["docker", "load", "-q"], stdin=image.stdout, stdout=sys.stderr)
    image.stdout.close()
    if image.wait() or loaded.returncode:
        sys.exit("loading the image into the world's store failed")
    return in_world([sys.executable, __file__, "inside", json.dumps(spec)], stdin=subprocess.DEVNULL).returncode


if __name__ == "__main__":
    if sys.argv[1] == "inside":
        inside(json.loads(sys.argv[2]))
    else:
        sys.exit(outside(json.loads(sys.argv[1])))
