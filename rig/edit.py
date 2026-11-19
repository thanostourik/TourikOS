#!/usr/bin/env python3
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOOK = "/usr/local/lib/tourikos/hooks/check-edit"
BASELINE_LIMIT = 900
NOTE_LIMIT = 600
worktree, spec, session = Path(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3]
state = Path(subprocess.run(["git", "-C", str(worktree), "rev-parse", "--absolute-git-dir"], check=True, text=True,
                            capture_output=True).stdout.strip()) / "tourikos" / "check"
notes = Path(f"/run/user/{os.getuid()}/tourikos/notes/{session}")


def runner_idle():
    try:
        with open(state / "runner.lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def wait_for_runner(limit):
    started = time.monotonic()
    idle = 0
    # twice in a row: the runner creates its lock file a moment before it takes the lock
    while idle < 2:
        if time.monotonic() - started > limit:
            sys.exit(f"the runner of {worktree} still runs after {limit} s")
        idle = idle + 1 if runner_idle() else 0
        time.sleep(0.05)
    return time.monotonic() - started


def hook(event, path):
    data = {"session_id": session, "cwd": str(worktree), "hook_event_name": event, "tool_name": "Edit",
            "tool_input": {"file_path": str(path), "old_string": "", "new_string": ""}, "tool_use_id": "rig"}
    if event == "PostToolUse":
        data["tool_response"] = {"filePath": str(path)}
    started = time.monotonic()
    done = subprocess.run(["sh", "-c", f"{HOOK} claude"], input=json.dumps(data, separators=(",", ":")).encode(),
                          cwd=worktree, capture_output=True)
    seconds = time.monotonic() - started
    if done.returncode:
        sys.exit(f"{HOOK} {event} exited {done.returncode}: {done.stderr.decode(errors='replace')}")
    text = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout.strip() else ""
    return started, seconds, text


def edit(change, original):
    path = worktree / change["file"]
    lines = original.split("\n")
    if lines.count(change["after"]) != 1:
        sys.exit(f"{change['file']} holds the line {change['after']!r} {lines.count(change['after'])} times, wanted once")
    index = lines.index(change["after"]) + 1
    hook("PreToolUse", path)
    path.write_text("\n".join(lines[:index] + [change["line"]] + lines[index:]))
    return index + 1, *hook("PostToolUse", path)


def names(text, change, line):
    return bool(change.get("names")) and f"{change['file']}:{line}:" in text and change["names"] in text


def note_that_names(change, line, started):
    while time.monotonic() - started < NOTE_LIMIT:
        for note in notes.glob("check-*"):
            try:
                text = note.read_text()
            except OSError:
                continue
            if names(text, change, line):
                return time.monotonic() - started, text
        time.sleep(0.005)
    return None, ""


def micros(seconds):
    return round(seconds * 1e6)


def show(title, text):
    print(f"{title}:\n{text or 'nothing'}", flush=True)


originals = {change["file"]: (worktree / change["file"]).read_text() for change in (spec["type"], spec["syntax"])}
print(f"rig-edit baseline {micros(wait_for_runner(BASELINE_LIMIT))}", flush=True)

line, started, seconds, text = edit(spec["type"], originals[spec["type"]["file"]])
show("the hook's output after the type error", text)
print(f"rig-edit hook {micros(seconds)}", flush=True)
if names(text, spec["type"], line):
    print(f"rig-edit named hook {micros(seconds)}", flush=True)
else:
    waited, note = note_that_names(spec["type"], line, started) if spec["type"].get("names") else (None, "")
    show("the note", note)
    print(f"rig-edit named note {micros(waited)}" if waited else "rig-edit named nothing", flush=True)
wait_for_runner(NOTE_LIMIT)
last = json.loads((state / "last.json").read_text()) if (state / "last.json").exists() else {}
if last.get("checks"):
    print(f"rig-edit pass {micros(last['seconds'])} {','.join(last['checks'])}", flush=True)

line, started, seconds, text = edit(spec["syntax"], originals[spec["syntax"]["file"]])
show("the hook's output after the syntax error", text)
named = f"Syntax error in {worktree / spec['syntax']['file']}: " in text
print(f"rig-edit syntax {micros(seconds)} {'named' if named else 'nothing'}", flush=True)
wait_for_runner(NOTE_LIMIT)
shutil.rmtree(notes, ignore_errors=True)
