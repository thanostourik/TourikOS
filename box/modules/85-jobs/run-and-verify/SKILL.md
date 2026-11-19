---
name: run-and-verify
description: Run a dev server or any other long-lived program as a job with tourikos-job, so it keeps running after the tool call and logs to a file. Wait for a port, URL, file, log line, process, or job with tourikos-wait instead of sleep or a polling loop. Check your work with tourikos-check.
---

# Run and verify

## Start a program that keeps running

```bash
tourikos-job start --name web -- pnpm dev
```

It prints the job's id, pid, and log, and returns at once:

```
job 1 (web): pid 4242, log /home/you/.local/state/tourikos/jobs/1f3a9c02/1.log
```

A job is a program that keeps running after the tool call that started it. It runs inside your
world and ends with it. Don't start a server with `&`, `nohup`, `setsid`, or `timeout 60 pnpm dev`.

- The words after `--` are the program and its arguments. For shell syntax, wrap them:
  `tourikos-job start --name api -- bash -c 'cd api && exec ./gradlew bootRun'`.
- The log is a plain file with the job's stdout and stderr. Read it with `tail`, `grep`, or `sed`.
- Every start writes a new log, so text of an earlier run is never in it.
- Starting a name that still runs stops the old job first. After a restart you never talk to the
  old server.
- A job ends when the program you started ends. Whatever that program left running in the
  background is ended with it.
- `tourikos-job list` shows each job's id, name, state, exit code, and log.
- `tourikos-job stop web` ends the job and everything it started. An id works too.

## Wait for something

Never `sleep`, and never loop on a log or a port. One command waits and returns the moment the
condition holds:

```bash
tourikos-wait port 3000                           # something accepts connections on 127.0.0.1:3000
tourikos-wait url http://127.0.0.1:3000/health    # the URL answers with a status under 400
tourikos-wait file dist/index.js                  # the path exists
tourikos-wait text 'ready in \d+ ms' "$log"       # a line of the file matches the Python regex
tourikos-wait exit 4242                           # the process is gone
tourikos-wait job build                           # the job ended; it prints the job's exit code
tourikos-wait -- pg_isready -h 127.0.0.1          # the command exits 0; it is rerun until it does
```

- It prints one line, such as `port 3000 is open after 1.3 s`.
- `--timeout <seconds>` sets how long it waits. The default is 60.
- `--job <id or name>` gives up the moment that job ends, and prints the last 20 lines of its log.
  Use it whenever you wait for something a job should do: a dead server never opens its port.
- Exit codes: 0 the condition holds, 1 it didn't hold in time or can't hold any more, 2 usage error.

The usual pair:

```bash
tourikos-job start --name web -- pnpm dev
tourikos-wait --job web port 3000 && curl -s http://127.0.0.1:3000/
```

## Start the app the repo profile names

The repo profile is one file per clone: `$(git rev-parse --git-common-dir)/tourikos/profile.toml`.
Every worktree of the clone reads the same file. A `[run.<name>]` entry in it says how to start a
program:

```toml
[run.web]
command = "pnpm dev"
ready = "port 3000"
```

```bash
tourikos-job start web
```

That one call starts the job and returns when it is ready, or fails with the end of its log when
the job dies first:

```
job 1 (web): pid 4242, log /home/you/.local/state/tourikos/jobs/1f3a9c02/1.log
port 3000 is open after 1.3 s
```

- `command` runs through `bash -c` in the worktree's top folder.
- `ready` holds the arguments of `tourikos-wait`, such as `"--timeout 120 url http://127.0.0.1:8080/health"`.
  Without `ready` the call returns at once.

## The rest of the repo profile

`tourikos-profile` prints the profile's path and content. The first check writes the file from
the repo's files, and so does `tourikos-profile init`. Edit it when a command is wrong or slow:

```toml
[install]
commands = ["pnpm exec playwright install chromium"]

[checks.typecheck]
command = "tourikos-tsc --noEmit --incremental --tsBuildInfoFile {state}/typecheck.tsbuildinfo --pretty false"
files = ["*.ts", "*.tsx"]

[checks.test]
command = "pnpm test"
kind = "test"
```

- `[install].commands` run in every new worktree, after the lockfile install.
- A check runs after each edit of a file that matches `files`. `*` crosses folders. A check of
  `kind = "test"` doesn't run after edits, unless it says `after_edit = true`.
- `dir = "apps/web"` runs a check in that folder. In a command, `{files}` stands for the edited
  paths and `{state}` for a folder for cache files.
- A command runs through `bash -c` with `node_modules/.bin` and `.venv/bin` on `PATH`.
- `tourikos-tsc` takes `tsc`'s arguments and answers like `tsc`: the same lines and exit code. A
  process behind it keeps the project in memory, so a check after an edit takes a fraction of a
  `tsc` run.

## Check your work

```bash
tourikos-check              # every check of the profile, tests too
tourikos-check typecheck    # one check
```

It reports against the baseline: the errors the worktree had before you started.

```
1 new error in typecheck:
  src/a.ts:3:7: TS2322: Type 'string' is not assignable to type 'number'.
2 errors were there before you started.
1 flaky test, not counted as new: tests/test_a.py: test_adds
```

- New errors are yours. The errors that were there before you started are not: leave them, unless
  the task is to fix them.
- `typecheck first ran after your edits, so it can't tell what they broke in other files`, then a
  list: the check had no earlier run to compare with. The listed errors are in files you didn't
  change. They count as there before from now on, so decide from the code whether one is yours.
  The list comes once, here or as a note in a tool result.
- A flaky test failed and then passed on a rerun of the same files.
- A check that can't start, times out, or is killed is reported as new at every run. Correct its
  command in the profile.
- Exit codes: 0 no new errors, 1 new errors, 2 no check to run or a profile that doesn't parse.

## Notes in tool results

After every edit the box checks the file's syntax and runs the profile's checks for that file.
Don't start them yourself. What they find comes with a tool result:

- `Syntax error in <path>: line 3, column 5: '}' expected.` The file you just wrote doesn't parse.
- `Checks after your last edit (tourikos-check):`, then the new errors, 20 at most. Your edits
  caused them.
- `typecheck: clean again`. Your last edit removed the new errors.
- No note: your edit added no error.

A slow check's note comes with a later tool result, or when you end the turn. It always describes
your newest edit, never an older one.
