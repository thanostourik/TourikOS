#!/usr/bin/env python3
import glob
import json
import random
import secrets
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

OUTSIDE = Path(__file__).resolve().parent.parent / "box" / "test" / "outside"
RULES = ("open.test", "secret.test")
SECRET = "rig-gate"
CLIENTS = (("direct", ("sudo", "-n"), "open.test"), ("passed", (), "open.test"), ("decrypted", (), "secret.test"))
CONNECTIONS = 100
DOWNLOAD = 512 << 20
UNLOAD = ("nft", "delete", "table", "inet", "tourikos_gate")
LOAD = ("systemctl", "reload", "tourikos-gate-table.service")


def sudo(*command, **kwargs):
    return subprocess.run(["sudo", "-n", *command], text=True, stdout=sys.stderr, **kwargs)


def up():
    sudo(str(OUTSIDE), "up", check=True)
    for rule in RULES:
        sudo("tourikos-gate", "allow", rule, check=True)
    sudo("tourikos-secret", "set", SECRET, "--host", "secret.test", input=secrets.token_hex(16), check=True)


def down():
    for command in (("tourikos-secret", "rm", SECRET), *(("tourikos-gate", "forget", rule) for rule in RULES),
                    (str(OUTSIDE), "down"), LOAD):
        sudo(*command, stderr=subprocess.DEVNULL)


def curl(prefix, write_out, url):
    return float(subprocess.run([*prefix, "curl", "-sSf", "-m", "600", "-H", "Connection: close", "-o", "/dev/null",
                                 "-w", write_out, url], check=True, capture_output=True, text=True).stdout)


def gate_memory():
    pid = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", "tourikos-gate.service"], check=True,
                         capture_output=True, text=True).stdout.strip()
    resident = next(line for line in Path(f"/proc/{pid}/status").read_text().splitlines() if line.startswith("VmRSS:"))
    return int(resident.split()[1]) * 1024


def timed(command, cwd):
    started = time.monotonic()
    subprocess.run(["bash", "-c", command], cwd=cwd, check=True, stdin=subprocess.DEVNULL, stdout=sys.stderr)
    return time.monotonic() - started


def say(name, value):
    print(f"rig-gate {name} {value}", flush=True)


def against_outside():
    say("gate_memory", gate_memory())
    for name, prefix, host in CLIENTS:
        say(f"gate_{name}_seconds", statistics.median(curl(prefix, "%{time_total}", f"https://{host}/bytes/3")
                                                      for _ in range(CONNECTIONS)))
    for name, prefix, host in CLIENTS:
        say(f"gate_{name}_rate", curl(prefix, "%{speed_download}", f"https://{host}/bytes/{DOWNLOAD}"))


def against_the_internet(spec):
    tmp = Path(spec["tmp"])
    say("gate_clone_verdict", subprocess.run(["tourikos-gate", "check", "github.com"], capture_output=True,
                                             text=True).stdout.split()[0])
    for suffix in random.sample(("", "_unloaded"), 2):
        if suffix:
            sudo(*UNLOAD, check=True)
        try:
            for pattern in spec["deps"]:
                for folder in glob.glob(pattern):
                    shutil.rmtree(folder, ignore_errors=True)
            home = tmp / f"home{suffix}"
            home.mkdir()
            cold = f"env -u pnpm_config_store_dir -u npm_config_store_dir HOME={home}"
            say(f"gate_install{suffix}_seconds", timed(f"{cold} {spec['install']}", "."))
            say(f"gate_clone{suffix}_seconds", timed(f"git clone -q {spec['clone']} {tmp}/clone{suffix}", "."))
        finally:
            if suffix:
                sudo(*LOAD, check=True)


if __name__ == "__main__":
    if sys.argv[1] == "down":
        down()
    else:
        up()
        try:
            against_outside()
        finally:
            down()
        against_the_internet(json.loads(sys.argv[1]))
