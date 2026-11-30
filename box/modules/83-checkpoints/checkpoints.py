import fcntl
import json
import os
import shutil
import subprocess
import sys
import time

DEV_POSTGRES = "/usr/local/lib/tourikos/dev-postgres"
WORKTREE_READY = "/usr/local/lib/tourikos/worktree-ready"
PREFIX = "refs/worktree/tourikos/checkpoints/"
IDENTITY = {"GIT_AUTHOR_NAME": "TourikOS", "GIT_AUTHOR_EMAIL": "tourikos@localhost",
            "GIT_COMMITTER_NAME": "TourikOS", "GIT_COMMITTER_EMAIL": "tourikos@localhost"}
REINSTALL = {"pnpm-lock.yaml": "pnpm install --frozen-lockfile --prefer-offline",
             "yarn.lock": "yarn install --immutable",
             "package-lock.json": "npm ci --prefer-offline"}
USAGE = "usage: tourikos-undo [<id>]"
SHOWN = 20


class GitError(Exception):
    pass


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def git(top, *args, index=None, stdin=b"", literal=False, ok=(0,)):
    env = dict(os.environ, **IDENTITY)
    if index:
        env["GIT_INDEX_FILE"] = index
    if literal:
        env["GIT_LITERAL_PATHSPECS"] = "1"
    result = subprocess.run(["git", "-C", top, *args], input=stdin, capture_output=True, env=env)
    if result.returncode not in ok:
        lines = result.stderr.decode(errors="replace").splitlines()
        raise GitError(f"git {args[0]} exited {result.returncode}: {lines[0] if lines else ''}")
    return result


def out(result):
    return result.stdout.decode().strip()


def locate(cwd):
    result = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel", "--absolute-git-dir"],
                            capture_output=True, text=True)
    if result.returncode:
        return None
    top, git_dir = result.stdout.splitlines()
    state = os.path.join(git_dir, "tourikos", "checkpoint")
    os.makedirs(state, exist_ok=True)
    return top, git_dir, state


def lock(state):
    file = open(os.path.join(state, "lock"), "a")
    fcntl.flock(file, fcntl.LOCK_EX)
    return file


def snapshot(top, git_dir, state, log):
    index = os.path.join(state, "index")
    if os.path.exists(os.path.join(git_dir, "index")):
        shutil.copy2(os.path.join(git_dir, "index"), index)
    elif os.path.exists(index):
        os.remove(index)
    added = git(top, "add", "-A", "--ignore-errors", index=index, ok=(0, 1))
    log.write(added.stderr.decode(errors="replace"))
    listed = subprocess.run([WORKTREE_READY, "--list"], cwd=top, capture_output=True)
    log.write(listed.stderr.decode(errors="replace"))
    paths = [path for path in listed.stdout.split(b"\n") if path]
    if paths:
        forced = git(top, "add", "-f", "--ignore-errors", "--pathspec-from-file=-", "--pathspec-file-nul",
                     index=index, stdin=b"\0".join(paths), literal=True, ok=(0, 1))
        log.write(forced.stderr.decode(errors="replace"))
    log.flush()
    return out(git(top, "write-tree", index=index)), index


def head(top):
    return out(git(top, "rev-parse", "-q", "--verify", "HEAD^{commit}", ok=(0, 1)))


def first_line(prompt):
    lines = [line.strip() for line in prompt.splitlines() if line.strip()]
    if lines and lines[0].startswith("[T3 Code: ") and lines[0].endswith("]"):
        lines.pop(0)
    return next(iter(lines), "")[:72]


def capture(harness):
    started = time.monotonic()
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    if not isinstance(data, dict) or not isinstance(data.get("cwd"), str):
        return
    found = locate(data["cwd"])
    if not found:
        return
    top, git_dir, state = found
    with open(os.path.join(state, "log"), "a") as log, lock(state):
        seconds, nanos = divmod(time.time_ns(), 10**9)
        cid = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(seconds)) + "-%04x" % (nanos * 65536 // 10**9)
        database = None
        if os.access(DEV_POSTGRES, os.X_OK):
            database = subprocess.Popen([DEV_POSTGRES, "restore-point", cid], cwd=top,
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        try:
            tree, _ = snapshot(top, git_dir, state, log)
            parent = head(top)
            message = f"{harness} {data.get('session_id', '')}: {first_line(str(data.get('prompt') or ''))}\n"
            commit = out(git(top, "commit-tree", tree, *(["-p", parent] if parent else []),
                             stdin=message.encode()))
            if database:
                try:
                    if database.wait(timeout=10):
                        log.write(f"{utc_now()} {harness} error: dev-postgres restore-point {cid} exited "
                                  f"{database.returncode}\n")
                except subprocess.TimeoutExpired:
                    database.kill()
                    log.write(f"{utc_now()} {harness} error: dev-postgres restore-point {cid} ran over 10 s; killed\n")
            git(top, "update-ref", "--create-reflog", "-m", "tourikos checkpoint", PREFIX + cid, commit)
        except GitError as error:
            log.write(f"{utc_now()} {harness} error: {error}\n")
            return
        log.write(f"{cid} {harness} ok {round((time.monotonic() - started) * 1000)} ms\n")


def checkpoints(top):
    listed = git(top, "for-each-ref", "--format=%(refname:lstrip=4)%00%(subject)", PREFIX)
    entries = []
    for line in listed.stdout.decode(errors="replace").splitlines():
        cid, _, subject = line.partition("\0")
        harness, _, rest = subject.partition(" ")
        entries.append((cid, harness, rest.partition(":")[2].strip()))
    return entries


def when(cid):
    stamp = time.strptime(cid[:16], "%Y%m%dT%H%M%SZ")
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", stamp)


def count(n, noun):
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def list_checkpoints(top):
    entries = checkpoints(top)
    if not entries:
        print("tourikos-undo: no checkpoints in this worktree yet")
        return 0
    if len(entries) > SHOWN:
        print(f"tourikos-undo: {len(entries) - SHOWN} older checkpoints not shown; "
              f"git for-each-ref {PREFIX} lists them all")
    for cid, harness, text in entries[-SHOWN:]:
        print(f"{cid}  {when(cid)}  {harness}  {text}")
    return 0


def restore(top, git_dir, state, cid):
    with open(os.path.join(state, "log"), "a") as log, lock(state):
        target = out(git(top, "rev-parse", "-q", "--verify", f"{PREFIX}{cid}^{{commit}}", ok=(0, 1)))
        if not target:
            print(f"tourikos-undo: no checkpoint {cid} in this worktree; run tourikos-undo to list them",
                  file=sys.stderr)
            return 1
        now, index = snapshot(top, git_dir, state, log)
        fields = git(top, "diff-tree", "-r", "-z", "--no-renames", "--name-status", target, now).stdout.split(b"\0")
        changes = list(zip(fields[0::2], fields[1::2]))
        removed = [path for status, path in changes if status == b"A"]
        restored = [path for status, path in changes if status != b"A"]
        git(top, "read-tree", "--reset", "-u", target, index=index)
        current = head(top)
        if changes:
            unstage = ["reset", "-q"] if current else ["rm", "-q", "--cached", "--ignore-unmatch"]
            git(top, *unstage, "--pathspec-from-file=-", "--pathspec-file-nul",
                stdin=b"\0".join(path for _, path in changes), literal=True)
        database = 0
        if os.access(DEV_POSTGRES, os.X_OK):
            database = subprocess.run([DEV_POSTGRES, "restore", cid], cwd=top, stdin=subprocess.DEVNULL).returncode
        entries = checkpoints(top)
        later = [entry[0] for entry in entries if entry[0] > cid]
        if later and not database:
            git(top, "update-ref", "--stdin", stdin="".join(f"delete {PREFIX}{c}\n" for c in later).encode())
        harness, text = next((entry[1:] for entry in entries if entry[0] == cid), ("", ""))
        print(f"tourikos-undo: back to {cid} ({harness}: {text}): "
              f"{count(len(restored), 'file')} restored, {len(removed)} removed")
        parent = out(git(top, "rev-parse", "-q", "--verify", f"{target}^", ok=(0, 1)))
        if parent and current and parent != current:
            old, new = (out(git(top, "rev-parse", "--short", commit)) for commit in (parent, current))
            print(f"tourikos-undo: HEAD moved since then, from {old} to {new}; the commits stay, "
                  f"and git reset {old} drops them too")
        for path in sorted({path.decode(errors="replace") for _, path in changes}):
            folder, name = os.path.split(path)
            if name in REINSTALL:
                where = f"cd {folder} && " if folder else ""
                print(f"tourikos-undo: {path} changed; reinstall: {where}{REINSTALL[name]}")
        if database:
            print("tourikos-undo: the database was not restored, so the later checkpoints stay")
            return 1
        if later:
            print(f"tourikos-undo: deleted {count(len(later), 'later checkpoint')}")
        return 0


def undo(args):
    if args in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    if len(args) > 1 or (args and args[0].startswith("-")):
        print(USAGE, file=sys.stderr)
        return 2
    found = locate(".")
    if not found:
        print("tourikos-undo: not inside a git worktree", file=sys.stderr)
        return 1
    top, git_dir, state = found
    try:
        return restore(top, git_dir, state, args[0]) if args else list_checkpoints(top)
    except GitError as error:
        print(f"tourikos-undo: {error}", file=sys.stderr)
        return 1


if sys.argv[1] == "capture":
    capture(sys.argv[2])
else:
    sys.exit(undo(sys.argv[2:]))
