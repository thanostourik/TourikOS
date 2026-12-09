# TourikOS

TourikOS turns a stock Ubuntu LTS server into a machine where coding agents, such as Claude Code
and Codex, are the only daily user. You clone repos onto it and drive the agents remotely, for
example from [T3 Code](https://github.com/pingdotgg/t3code).

It is not a new distribution. It is a set of modules that one re-runnable installer applies on top
of stock Ubuntu, and each change is kept only if a benchmark shows it helps.

## What a session gets

- **Speed.** Tuned disks, caches, and toolchains. `git worktree add` returns a worktree with
  dependencies installed in under 2 seconds.
- **Its own world.** Each agent session runs in an isolated environment: its own memory limit,
  its own network namespace (so every session has its own `localhost:3000`), its own Docker (so a
  repo's compose stack runs unchanged), and its own temp folders. Many agents run in parallel
  without colliding.
- **Computer use.** A headless desktop, a browser, and an Android emulator per world, so agents can
  drive what they build and record the evidence.
- **A run and verify loop.** Long-running programs become jobs whose output can be queried later.
  Checks report only the errors the agent introduced, and arrive in the tool result right after an
  edit.
- **Previews.** A URL per world on your Tailscale tailnet, with a QR code to open it on a phone,
  and a stream of the desktop or emulator screen.
- **An egress gate and secrets.** All outgoing traffic passes through a logging gate, and real
  credentials can live on the box without the agents being able to read or leak them.

## Install

You need a machine with a fresh Ubuntu 26.04 LTS server install and a user account for the agents.

1. Log in as that user and clone the repo:

   ```bash
   sudo install -d -o "$USER" /srv/TourikOS
   git clone https://github.com/thanostourik/TourikOS.git /srv/TourikOS
   ```

2. Run the installer. It applies every module in `box/modules`, in order:

   ```bash
   sudo /srv/TourikOS/box/install
   ```

   To put `/home` and Docker's data on a separate disk, pass its device. The installer formats it
   only if it is blank, and stops if it holds any other data:

   ```bash
   sudo TOURIKOS_DATA_DEVICE=/dev/disk/by-partlabel/tourikos-data /srv/TourikOS/box/install
   ```

3. Check the result. Every module has a check:

   ```bash
   sudo /srv/TourikOS/box/check
   ```

Running the installer again changes nothing on a box that is already up to date. Both commands
accept module names to run only some modules, for example `sudo box/check 80-worlds`.

Previews need the box on a Tailscale tailnet. If the installer reports that Tailscale is logged
out, run `sudo tailscale login`.

## Repository layout

- `box/`: the installer, the checks, and one folder per module.
- `rig/`: the benchmark rig, which times real tasks on real repos under each configuration. The
  repos are your own: define them in `rig/repos.py` and their mirrors in `vm/mirrors.tsv`, which
  git ignores. `box/test/sessions` runs its agent sessions in the repo that `TARGET_REPO` names
  there.
- `miner/`: the transcript miner, which reads agent transcripts and ranks where agents lose time
  and which errors cause retries.
- `meter/`: measures the RAM and CPU of each agent session.
- `vm/`: a Vagrant VM for developing and testing the modules.
- `.plans/`: the [roadmap](.plans/2026-10-28-roadmap.md), with the goals, principles, measured
  targets, and each phase, plus the plans of the work in progress.

TourikOS is developed by coding agents. [AGENTS.md](AGENTS.md) holds the rules they follow.

## License

[MIT](LICENSE)
