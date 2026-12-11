import json
import os
import sys
import time

BUDGET = 8000
BUSY_SECONDS = 30
event, folder = sys.argv[1:]


# Codex's hooks run outside the world of its thread's commands, which numbers its processes for itself
def in_a_world(pid):
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                with open(f"/proc/{entry}/status", encoding="utf-8", errors="replace") as file:
                    numbers = next(line for line in file if line.startswith("NSpid:")).split()
            except OSError:
                continue
            if numbers[2:3] == [str(pid)]:
                return True
    return False


def alive(marker):
    try:
        with open(marker) as file:
            pid = int(file.read())
        os.kill(pid, 0)
    except PermissionError:
        return True
    except ProcessLookupError:
        return in_a_world(pid)
    except (OSError, ValueError):
        return False
    return True


# the folder goes when a runner removes the last busy marker of a session with no notes
def names():
    try:
        return os.listdir(folder)
    except FileNotFoundError:
        return []


def busy():
    held = False
    for name in names():
        if name.startswith(".busy-"):
            marker = os.path.join(folder, name)
            if alive(marker):
                held = True
            else:
                try:
                    os.unlink(marker)
                except FileNotFoundError:
                    pass
    return held


if event == "Stop":
    deadline = time.monotonic() + BUSY_SECONDS
    while busy() and time.monotonic() < deadline:
        time.sleep(0.05)

taken = os.path.join(folder, f".taken-{os.getpid()}")
notes, size = [], 0
for name in sorted(name for name in names() if not name.startswith(".")):
    path = os.path.join(folder, name)
    try:
        length = os.stat(path).st_size
        if notes and size + length > BUDGET:
            break
        os.rename(path, taken)
    except FileNotFoundError:
        continue
    with open(taken, encoding="utf-8", errors="replace") as file:
        text = file.read().strip()
    os.unlink(taken)
    if text:
        notes.append(text)
        size += length
if not notes:
    sys.exit(0)
text = "\n\n".join(notes)
if event == "Stop":
    print(json.dumps({"decision": "block", "reason": text}))
else:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))
