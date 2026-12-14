import fcntl
import json
import os
import re
import sys
import time

BUDGET = 8000
BUSY_SECONDS = 30
WORLD = re.compile(r"""exec /usr/local/lib/tourikos/world/thread [\w.-]+ "\$0" 3<<'(TOURIKOS_COMMAND_\d+)'\n(.*)\n\1""", re.S)
TOKEN = re.compile(r"""[ \t]+|\\\n|\#[^\n]*|<<<|<<-?|[;&|()\n<>]|(?:[^ \t;&|()\n<>'"\\`]+|'[^']*'|"(?:[^"\\]|\\.)*"|`[^`]*`|\\.)+""", re.S)
DURATION = re.compile(r"[ \t]+(\d+(?:\.\d*)?|\.\d+)([smhd]?)(?=[ \t;&|()\n<>]|$)")
SECONDS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
event, folder = sys.argv[1:3]


def waited(command):
    wrapped = WORLD.fullmatch(command)
    if wrapped:
        command = wrapped[2]
    position, loops, first = 0, 0, True
    heredocs = []
    while position < len(command):
        match = TOKEN.match(command, position)
        if not match:
            return False
        token, position = match[0], match.end()
        if token.startswith((" ", "\t", "#", "\\\n")):
            continue
        if token in ("<<", "<<-"):
            delimiter = re.compile(r"""[ \t]*(['"]?)([\w.-]+)\1(?=\s|[;&|<>]|$)""").match(command, position)
            if not delimiter:
                return False
            heredocs.append((r"\t*" if token == "<<-" else "") + re.escape(delimiter[2]))
            position = delimiter.end()
        elif token in (";", "&", "|", "(", ")", "\n"):
            first = True
            if token == "\n":
                for delimiter in heredocs:
                    end = re.compile(f"^{delimiter}$", re.M).search(command, position)
                    if not end:
                        return False
                    position = end.end() + 1
                heredocs.clear()
        elif first:
            if token in ("while", "until", "for"):
                loops += 1
            elif token == "done":
                loops = max(0, loops - 1)
            elif token in ("sleep", "/bin/sleep", "/usr/bin/sleep"):
                duration = DURATION.match(command, position)
                if loops or duration and float(duration[1]) * SECONDS[duration[2]] >= 5:
                    return True
            first = token in ("while", "until", "do", "if", "then", "elif", "else", "{", "!", "exec", "command")
    return False


def nudge(call, command):
    if not waited(json.loads(command)):
        return
    os.makedirs(folder, exist_ok=True)
    try:
        # Claude Code reports the same failed call twice.
        open(os.path.join(folder, ".sleep-" + call), "x").close()
    except FileExistsError:
        return
    path = os.path.join(folder, f".sleep.{os.getpid()}")
    with open(path, "w") as file:
        file.write("This command waited with `sleep`. `tourikos-wait` returns the moment a condition holds:\n"
                   "`tourikos-wait port 3000`, `tourikos-wait text 'Ready' server.log` (the `run-and-verify` skill has the rest).")
    os.replace(path, os.path.join(folder, "sleep"))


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
            try:
                with open(marker) as file:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if os.path.samestat(os.fstat(file.fileno()), os.stat(marker)):
                        os.unlink(marker)
                    else:
                        held = True
            except BlockingIOError:
                held = True
            except FileNotFoundError:
                pass
    return held


if len(sys.argv) > 3:
    nudge(*sys.argv[3:])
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
