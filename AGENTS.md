# TourikOS

TourikOS turns a stock Ubuntu LTS server into a machine where coding agents are the only daily user.
The goals, principles, and phases are in the [roadmap](.plans/2026-10-28-roadmap.md).

This file is what you follow. `CLAUDE.md` only points here.

## How development works

Plans have three levels. Each level is written only when work reaches it, so no plan goes stale
before it's used.

1. **Roadmap** (`.plans/2026-10-28-roadmap.md`): goals, principles, and each phase in a few lines,
   with its exit criteria and status.
2. **Phase file**, for example `.plans/2026-10-28-phase-0-measure.md`: the phase's goal, its steps
   in a few lines each, and its exit criteria. Write it when the phase before it is nearly done.
3. **Step plan**, for example `.plans/2026-11-02-phase-0-transcript-miner.md`: the detailed plan for
   one step. Write it when the step starts.

Rules:

- Keep the levels in sync. When a step's results change its phase file or the roadmap, update them
  on the same branch. Example: the rig shows ZFS is fastest, so the Phase 1 file and the roadmap's
  targets change too.
- Keep the `Status:` lines current: `planned`, `next`, `in progress`, `done`.
- A phase is done only when its exit criteria are met, measured by the benchmark rig or the
  transcript miner.
- Plans are flat files in `.plans/`. Temporary notes go in `.plans/scratch/`, which git ignores.

## Verifying the box

- A change to modules: `box/test/run <module>...` installs them twice on the test VM `tourikos-box`
  from its snapshot `stock`, then runs their checks.
- A change that could break a new machine, such as a version pin, a new module, or the desktop
  playbook's TourikOS roles: `box/test/rebuild`. It builds a new VM from the base image, installs
  every module and runs the desktop playbook, runs both again with no change, and runs every check.
  It takes about 30 minutes. Run it before a phase is marked done. It uses the desktop repo's
  `main`; for an unmerged desktop change, set `BOX_TEST_DESKTOP_REF=<branch>`.
