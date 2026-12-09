#!/usr/bin/env python3
import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

from claims import CHANGES
from repos import REPOS, STAND_IN, TARGET_REPO

REPO_ORDER = tuple(REPOS)
FILESYSTEMS = ("ext4", "xfs", "zfs")
STRATEGIES = ("plain", "reflink", "overlay", "zfs-clone")
BASELINE_TASKS = ("clone", "install-cold", "install-warm", "build", "typecheck", "test", "git-status", "start",
                  "start-desktop", "browser", "db-clone", "merge", "stack")
FS_TASKS = ("clone", "install-cold", "install-warm", "build", "git-status", "db-clone")
VARIANT_TASKS = (("eatmydata", "install-warm"), ("pg-nosync", "db-clone"), ("pg-nosync", "start"),
                 ("tmpfs-out", "build"))
NOISY_SHARE = 0.25
NOISY_SECONDS = 0.05
COMPARE_SHARE = 0.20
MB = 1 << 20
COST_ORDER = ("plain", "reflink", "zfs-clone", "overlay")
HALF = 0.5
NO_LOSS = 1.25
NOISE_FLOOR = 0.05
CLEAR_GAIN = 0.90
BIG_LOSS = 1.25
STAND_IN_WEIGHT = 5
HOOK_TARGET = 5.0
EDIT_TARGET = 2.0
EDIT_TIMES = (("edit_named_seconds", "Error named s"), ("edit_hook_seconds", "Hook s"),
              ("edit_pass_seconds", "Checks' pass s"), ("edit_syntax_seconds", "Syntax error named s"))
PREVIEW_TIMES = (("preview_command_seconds", "`tourikos-preview` ms"), ("preview_first_seconds", "First page through the URL ms"),
                 ("preview_inside_seconds", "The same page inside the world ms"))
GATE_ROWS = (("A new connection, direct ms", "gate_direct_seconds", 1000),
             ("A new connection, passed through ms", "gate_passed_seconds", 1000),
             ("A new connection, decrypted ms", "gate_decrypted_seconds", 1000),
             ("Download, direct MiB/s", "gate_direct_rate", 1 / MB),
             ("Download, passed through MiB/s", "gate_passed_rate", 1 / MB),
             ("Download, decrypted MiB/s", "gate_decrypted_rate", 1 / MB),
             ("The gate's idle memory MB", "gate_memory", 1 / MB),
             ("Install, table loaded s", "gate_install_seconds", 1),
             ("Install, table unloaded s", "gate_install_unloaded_seconds", 1),
             ("Clone, table loaded s", "gate_clone_seconds", 1),
             ("Clone, table unloaded s", "gate_clone_unloaded_seconds", 1))
GATE_PAIRS = (("install", "gate_install_seconds", "gate_install_unloaded_seconds"),
              ("clone", "gate_clone_seconds", "gate_clone_unloaded_seconds"))
TASK_ORDER = (*BASELINE_TASKS, "worktree")


def load(run_dir: Path):
    measurements = run_dir / "measurements.jsonl"
    lines = measurements.read_text().splitlines() if measurements.exists() else []
    rows = [json.loads(line) for line in lines if line.strip()]
    env = json.loads((run_dir / "env.json").read_text())
    return rows, env


def cells(rows):
    grouped = defaultdict(list)
    for row in rows:
        if row["task"] != "postgres" and not row.get("warmup"):
            grouped[(row["repo"], row["fs"], row["task"], row["strategy"], row["variant"])].append(row)
    return {key: summarize(found) for key, found in grouped.items()}


def summarize(rows):
    if any(row.get("skipped") for row in rows):
        return {"skipped": rows[0]["skipped"]}
    times = [row["seconds"] for row in rows if row.get("ok")]
    failed = [row for row in rows if not row.get("ok")]
    if not times:
        return {"failed": True, "rows": rows}
    median = statistics.median(times)
    spread = max(times) - min(times)
    first = rows[0]
    return {
        "median": median, "min": min(times), "max": max(times), "spread": spread, "n": len(times),
        "noisy": spread > NOISY_SHARE * median and spread > NOISY_SECONDS,
        "rows": rows, "first": first, "failed_reps": len(failed),
    }


def seconds(value):
    if value >= 100:
        return f"{value:.0f}"
    if value >= 10:
        return f"{value:.1f}"
    return f"{value:.2f}"


def cell_text(cell, mark_single=False):
    if cell is None:
        return "n/a"
    if "skipped" in cell:
        return "n/a (probe)"
    if cell.get("failed"):
        return "FAIL"
    text = seconds(cell["median"])
    if cell["noisy"]:
        text += " *"
    if mark_single and cell["n"] == 1:
        text += " ¹"
    if cell["failed_reps"]:
        text += " †"
    return text


def table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(value) for value in row) + " |" for row in rows]
    return "\n".join(lines)


def repos_in(found):
    present = {key[0] for key in found}
    return [repo for repo in REPO_ORDER if repo in present]


def baseline(found):
    repos = repos_in(found)
    rows = []
    for task in BASELINE_TASKS:
        values = [cell_text(found.get((repo, "ext4", task, None, "stock"))) for repo in repos]
        if any(value != "n/a" for value in values):
            rows.append([task, *values])
    return table(["Task, median s", *[f"`{repo}`" for repo in repos]], rows)


def filesystems(found):
    rows = []
    for task in FS_TASKS:
        for repo in repos_in(found):
            values = [cell_text(found.get((repo, fs, task, None, "stock")), mark_single=True) for fs in FILESYSTEMS]
            if any(value != "n/a" for value in values):
                rows.append([task, f"`{repo}`", *values])
    return table(["Task", "Repo", "ext4", "XFS", "ZFS"], rows)


def worktree_text(cell):
    text = cell_text(cell)
    if cell is None or "skipped" in cell or cell.get("failed"):
        return text
    first = cell["first"]
    if "check_seconds" not in first:
        return text
    lines = (first.get("git_status") or "").splitlines()
    extra = [line for line in lines if line not in (first.get("base_git_status") or "").splitlines()]
    head_ok = first.get("head_ok", first.get("git_clean") or first.get("git_status") != first.get("base_git_status"))
    problems = [f"git: {', '.join(extra)}"] if extra else []
    if not head_ok:
        problems.append("wrong HEAD")
    status = ", ".join(lines)
    if not first.get("check_ok"):
        problems.append(f"check exit {first['check_exit_code']}, base {first['base_check_exit_code']}")
    if first.get("included_ok") is False:
        problems.append("include copy differs")
    verdict = "; ".join(problems) or ("ok" + (f", like base: {status}" if status else ""))
    stale = f", {first['stale_paths']} stale" if first.get("stale_paths") else ""
    return f"{text} / {seconds(first['check_seconds'])} ({verdict}{stale})"


def worktrees(found):
    rows = []
    for repo in repos_in(found):
        for strategy in (*STRATEGIES, "hook"):
            values = [worktree_text(found.get((repo, fs, "worktree", strategy, "stock"))) for fs in FILESYSTEMS]
            if any(value != "n/a" for value in values):
                rows.append([f"`{repo}`", strategy, *values])
    return table(["Repo", "Strategy", "ext4", "XFS", "ZFS"], rows)


def variants(found):
    rows = []
    for variant, task in VARIANT_TASKS:
        for repo in repos_in(found):
            for fs in FILESYSTEMS:
                stock = found.get((repo, fs, task, None, "stock"))
                changed = found.get((repo, fs, task, None, variant))
                if changed is None:
                    continue
                change = "n/a"
                if stock and "median" in stock and "median" in changed:
                    change = f"{(changed['median'] / stock['median'] - 1) * 100:+.0f}%"
                rows.append([variant, task, f"`{repo}`", fs, cell_text(stock), cell_text(changed), change])
    return table(["Variant", "Task", "Repo", "FS", "Stock s", "Variant s", "Change"], rows)


def resources(rows):
    grouped = defaultdict(list)
    postgres = {}
    for row in rows:
        if row["task"] == "postgres":
            postgres[row["repo"]] = max(postgres.get(row["repo"], 0), row["memory_peak"])
        elif row["fs"] == "ext4" and row["variant"] == "stock" and row.get("ok") and "memory_peak" in row:
            name = row["task"] + (f" {row['strategy']}" if row["strategy"] else "")
            grouped[(row["repo"], name)].append(row)
    lines = []
    for repo in REPO_ORDER:
        for (row_repo, name), found in grouped.items():
            if row_repo != repo:
                continue
            peak = max(row["memory_peak"] for row in found)
            largest = max(row["largest_process"] for row in found)
            cpu = statistics.median(row["cpu_seconds"] for row in found)
            cores = max(row["cpu_seconds"] / row.get("rep_seconds", row["seconds"]) for row in found if row["seconds"] > 0)
            lines.append([f"`{repo}`", name, f"{peak / MB:,.0f}", f"{largest / MB:,.0f}", f"{cpu:.1f}", f"{cores:.1f}"])
        if repo in postgres:
            lines.append([f"`{repo}`", "Postgres container", f"{postgres[repo] / MB:,.0f}", "", "", ""])
    return table(["Repo", "Task (ext4)", "memory.peak MB", "Largest process MB", "CPU s, median", "Cores, max"],
                 lines)


def spread_of(values):
    return {"median": statistics.median(values), "min": min(values), "max": max(values)} if values else None


def browser_steps(rows):
    steps = {"drive": [row["seconds"] for row in rows]}
    for row in rows:
        for step, value in row["browser_seconds"].items():
            steps.setdefault(step, []).append(value)
    return steps


def browser_drive(rows):
    tables = []
    for fs in FILESYSTEMS:
        found = [row for row in rows if row["task"] == "browser" and row["fs"] == fs and not row.get("warmup") and row.get("ok")]
        if found:
            tables.append(f"### {fs}\n\n" + table(["Step", "Median s (min to max)", "Reps"],
                                                   [[step, span_text(spread_of(values)), len(values)]
                                                    for step, values in browser_steps(found).items()]))
    return "\n\n".join(tables)


def edit_times(rows, field):
    return spread_of([row[field] for row in rows if row.get("ok") and not row.get("warmup") and row.get(field) is not None])


def named_in(rows):
    places = [row["edit_named_in"] for row in rows if row.get("ok") and not row.get("warmup")]
    return ", ".join(f"{place} {places.count(place)}" for place in dict.fromkeys(places)) or "no rep passed"


def edit_check(rows):
    found = [row for row in rows if row["task"] == "edit-check"]
    return table(["Repo", *[title + " (min to max)" for _, title in EDIT_TIMES], "Named in, reps", "Checks"],
                 [[f"`{repo}`", *[span_text(edit_times(of_repo, field)) for field, _ in EDIT_TIMES], named_in(of_repo),
                   of_repo[-1].get("edit_pass_checks", "-")]
                  for repo in REPO_ORDER for of_repo in [[row for row in found if row["repo"] == repo]] if of_repo])


def millis_text(found):
    if found is None:
        return "no time"
    return f"{found['median'] * 1000:.0f} ({found['min'] * 1000:.0f} to {found['max'] * 1000:.0f})"


def preview_urls(rows):
    return ", ".join(dict.fromkeys(row["preview_url"].rsplit(":", 1)[0] for row in rows
                                   if row.get("ok") and not row.get("warmup"))) or "-"


def preview(rows):
    found = [row for row in rows if row["task"] == "preview"]
    return table(["Repo", *[title + " (min to max)" for _, title in PREVIEW_TIMES], "URL without its port"],
                 [[f"`{repo}`", *[millis_text(edit_times(of_repo, field)) for field, _ in PREVIEW_TIMES], preview_urls(of_repo)]
                  for repo in REPO_ORDER for of_repo in [[row for row in found if row["repo"] == repo]] if of_repo])


def scaled(found, scale):
    return found and {name: value * scale for name, value in found.items()}


def gate_rows(runs_rows):
    return [[title, *[span_text(scaled(edit_times(rows, field), scale)) for rows in runs_rows]] for title, field, scale in GATE_ROWS]


def gate(rows):
    found = [row for row in rows if row["task"] == "gate"]
    verdicts = ", ".join(dict.fromkeys(str(row.get("gate_clone_verdict")) for row in found if row.get("ok")))
    return table(["Number", "Median (min to max)"], gate_rows([found])) + f"\n\nThe gate's verdict for `github.com`: {verdicts or 'no rep passed'}."


def noisy_list(found):
    noisy = [(key, cell) for key, cell in sorted(found.items(), key=lambda item: str(item[0]))
             if cell.get("noisy")]
    if not noisy:
        return "None."
    return "\n".join(f"- `{key[0]}` {key[1]} {key[2]}{' ' + key[3] if key[3] else ''} {key[4]}: median "
                     f"{seconds(cell['median'])} s, min {seconds(cell['min'])}, max {seconds(cell['max'])}"
                     for key, cell in noisy)


def failures(found):
    failed = [(key, cell) for key, cell in sorted(found.items(), key=lambda item: str(item[0]))
              if cell.get("failed") or cell.get("failed_reps")]
    if not failed:
        return "None."
    lines = []
    for key, cell in failed:
        row = next(row for row in cell["rows"] if not row.get("ok"))
        reason = row.get("error") or f"exit {row.get('exit_code')}, see {row.get('log')}"
        count = f"{cell['failed_reps']} of {len(cell['rows'])} reps" if cell.get("failed_reps") else "every rep"
        lines.append(f"- `{key[0]}` {key[1]} {key[2]}{' ' + key[3] if key[3] else ''} {key[4]}, {count}: {reason}")
    return "\n".join(lines)


def report(rows, env):
    found = cells(rows)
    wall = env.get("wall_seconds")
    return "\n\n".join([
        f"# Rig report {env['run']}",
        f"{env.get('os')}, kernel {env.get('kernel')}, {env.get('cpus')} CPUs, {env.get('memory_kb', 0) // 1024:,} MB. "
        f"Wall time {wall / 60:.1f} min. " if wall else "",
        f"Probes: {json.dumps(env.get('probes'))}. Apt: {json.dumps(env.get('apt'))}.",
        "Cells give the median of the timed reps in seconds. `*` marks a noisy cell (spread over 25% of the "
        "median and over 50 ms). `¹` marks a single sample. `†` marks a cell where some reps failed; its median "
        "is over the reps that passed, and Failures lists why.",
        "## Failures",
        failures(found),
        "## Noisy cells",
        noisy_list(found),
        "## 1. Baseline, stock Ubuntu on ext4",
        baseline(found),
        "## 2. Filesystems",
        filesystems(found),
        "## 3. Worktree strategies",
        "Each cell: ready time / first check time (correctness, files that name the base worktree's path).",
        worktrees(found),
        "## 4. Speed over safety",
        variants(found),
        "## 5. Memory and CPU",
        "Highest `memory.peak` and largest process over every rep on ext4, the warm-up included; cores = CPU seconds ÷ wall seconds.",
        resources(rows),
        *(["## 6. Browser drive", "The drive and each of its steps, over the timed reps that passed.", browser_drive(rows)]
          if any(row["task"] == "browser" for row in rows) else []),
        *(["## 7. Edit check",
           "A new worktree, then one fixed edit that adds a type error: the time from the edit hook's start to the output "
           "that names the error, which is the hook's own output or a note. Then a syntax error, and the hook's time.",
           edit_check(rows)] if any(row["task"] == "edit-check" for row in rows) else []),
        *(["## 8. Preview",
           "A dev server in a new world: the time `tourikos-preview <port>` takes, the first page fetched through the URL "
           "from outside the world, and the same page fetched inside the world.",
           preview(rows)] if any(row["task"] == "preview" for row in rows) else []),
        *(["## 9. Gate",
           "Against the stand-in for the outside: a request on a new connection and a 512 MiB download, by root, whom the "
           "gate doesn't catch (direct), and by the box user to a passed-through host and to a decrypted one. Then a real "
           "install and a real clone with the gate's table loaded and unloaded.",
           gate(rows)] if any(row["task"] == "gate" for row in rows) else []),
    ]) + "\n"


def compare(first_dir: Path, second_dir: Path):
    first_rows, first_env = load(first_dir)
    second_rows, second_env = load(second_dir)
    first, second = cells(first_rows), cells(second_rows)
    lines = [f"# Compare {first_env['run']} with {second_env['run']}"]
    changed = {repo for repo in REPO_ORDER
               if first_env["mirrors"].get(repo) != second_env["mirrors"].get(repo)}
    if changed:
        lines.append(f"WARNING: the runs benchmarked different commits of {', '.join(sorted(changed))}.")
    rows = []
    outside = 0
    for key in sorted(set(first) & set(second), key=str):
        a, b = first[key], second[key]
        if "median" not in a or "median" not in b:
            rows.append([*describe_key(key), cell_text(a), cell_text(b), "", "n/a"])
            continue
        delta = b["median"] - a["median"]
        within = abs(delta) <= COMPARE_SHARE * a["median"] or abs(delta) <= max(a["spread"], b["spread"])
        outside += not within
        rows.append([*describe_key(key), seconds(a["median"]), seconds(b["median"]),
                     f"{delta / a['median'] * 100:+.0f}%" if a["median"] else "", "yes" if within else "**no**"])
    lines.append(f"{outside} of {len(rows)} cells are outside 20% and outside the larger spread.")
    lines.append(table(["Repo", "FS", "Task", "Variant", "First s", "Second s", "Change", "Within"], rows))
    return "\n\n".join(lines) + "\n"


def describe_key(key):
    repo, fs, task, strategy, variant = key
    return [f"`{repo}`", fs, task + (f" {strategy}" if strategy else ""), variant]


def write(run_dir: Path):
    rows, env = load(run_dir)
    (run_dir / "report.md").write_text(report(rows, env))


def load_run(spec):
    found, env = {}, None
    for folder in spec.split(","):
        rows, folder_env = load(Path(folder))
        found.update(cells(rows))
        env = env or folder_env
    return {"label": " + ".join(Path(folder).name for folder in spec.split(",")), "cells": found, "env": env}


def holds(results):
    return sum(bool(result) for result in results) >= min(len(results), 2)


def passed(cell):
    return cell is not None and "median" in cell and not cell["failed_reps"]


def span(cell, measure="seconds"):
    if not passed(cell):
        return None
    values = [row["check_seconds" if measure == "check" else "seconds"] for row in cell["rows"]
              if row.get("ok") and (measure != "check" or "check_seconds" in row)]
    return {"median": statistics.median(values), "min": min(values), "max": max(values)} if values else None


def beats(a, b):
    return a is not None and b is not None and a["max"] < b["min"]


def span_text(found):
    if found is None:
        return "no time"
    return f"{seconds(found['median'])} ({seconds(found['min'])} to {seconds(found['max'])})"


def row_correct(row):
    extra = set((row.get("git_status") or "").splitlines()) - set((row.get("base_git_status") or "").splitlines())
    return row["check_ok"] and not extra and row.get("head_ok", True) and row.get("included_ok", True)


def correct(cell):
    checked = [row for row in cell["rows"] if "check_ok" in row] if passed(cell) else []
    return bool(checked) and all(map(row_correct, checked))


def first_result(cell):
    ok = [row for row in cell["rows"] if row.get("ok")] if passed(cell) else []
    checked = [row for row in ok if "check_seconds" in row]
    if not checked:
        return None
    if len(checked) == len(ok):
        return statistics.median(row["seconds"] + row["check_seconds"] for row in checked)
    return cell["median"] + statistics.median(row["check_seconds"] for row in checked)


def worktree_cell(run, repo, fs, strategy, variant="stock"):
    return run["cells"].get((repo, fs, "worktree", strategy, variant))


def reference_ok(cell, strategy):
    # plain is the reference strategy, so it must be correct; another one's stock cell may not be, like overlay on the stand-in repo
    return passed(cell) and (strategy != "plain" or correct(cell))


def outcome(reference, candidate, strategy, measure="seconds"):
    if reference is None or candidate is None:
        return "missing"
    if not reference_ok(reference, strategy):
        return "bad reference"
    if not passed(candidate):
        return "fails"
    if strategy and not correct(reference) and measure != "correct":
        # times don't count against an incorrect stock worktree, and the candidate is no less correct
        return "even"
    if strategy and not correct(candidate):
        return "not correct"
    if measure == "correct":
        return "beats" if not correct(reference) else "even"
    mine, base = span(candidate, measure), span(reference, measure)
    return "beats" if beats(mine, base) else "slower" if beats(base, mine) else "even"


def judge(pairs, strategy, measure="seconds"):
    found = [outcome(reference, candidate, strategy, measure) for reference, candidate in pairs]
    if "fails" in found or "not correct" in found:
        return "fails", found
    if "bad reference" in found or "missing" in found:
        return "incomplete", found
    if holds([result == "slower" for result in found]):
        return "slower", found
    return ("beats" if holds([result == "beats" for result in found]) else "even"), found


def cell_name(task, strategy, measure="seconds"):
    return task + (f" {strategy}" if strategy else "") + (", first check" if measure == "check" else "")


def plain_wrong(judged, fs):
    repos = [repo for repo in REPO_ORDER if any(worktree_cell(run, repo, fs, "plain") for run in judged)]
    return [f"`{repo}` in run {n}" for n, run in enumerate(judged, 1) for repo in repos
            if not reference_ok(worktree_cell(run, repo, fs, "plain"), "plain")]


def worktree_winner(runs, fs, judged=None):
    judged = judged or runs
    repos = [repo for repo in REPO_ORDER if any(worktree_cell(run, repo, fs, "plain") for run in judged)]
    wrong = plain_wrong(judged, fs)
    if wrong:
        return None, [f"plain isn't correct on {', '.join(wrong)}: fix the rig or the repo profile first (rule 1)"]
    notes = []
    if STAND_IN not in repos:
        return None, notes + [f"no `{STAND_IN}` worktree cells, so rule 2 has no metric"]
    candidates = []
    for strategy in STRATEGIES[1:]:
        found = [(n, repo, worktree_cell(run, repo, fs, "plain"), worktree_cell(run, repo, fs, strategy))
                 for n, run in enumerate(judged, 1) for repo in repos]
        if all(cell is None for *_, cell in found):
            continue
        if any(cell and "skipped" in cell for *_, cell in found):
            notes.append(f"{strategy}: n/a, its probe failed")
            continue
        wrong = [f"`{repo}` in run {n}" for n, repo, plain, cell in found
                 if outcome(plain, cell, "plain") in ("missing", "fails", "not correct")]
        if wrong:
            notes.append(f"{strategy}: not correct on {', '.join(wrong)} (rule 1)")
            continue
        pairs = [(worktree_cell(run, STAND_IN, fs, strategy), worktree_cell(run, STAND_IN, fs, "plain")) for run in runs]
        if not holds([passed(plain) and mine["median"] <= HALF * plain["median"] and beats(span(mine), span(plain))
                      for mine, plain in pairs]):
            medians = ", ".join(f"{seconds(mine['median'])} s against {seconds(plain['median'])} s" if passed(plain)
                                else "plain failed" for mine, plain in pairs)
            notes.append(f"{strategy}: doesn't beat plain clearly on `{STAND_IN}`: {medians} (rule 3)")
            continue
        losses = []
        for run in runs:
            times = [(repo, first_result(worktree_cell(run, repo, fs, strategy)),
                      first_result(worktree_cell(run, repo, fs, "plain"))) for repo in repos]
            losses.append([f"`{repo}` {seconds(mine)} s against {seconds(plain)} s" for repo, mine, plain in times
                           if mine is not None and plain is not None and mine > NO_LOSS * plain])
        if not holds([not lost for lost in losses]):
            notes.append(f"{strategy}: time to first result over 25% above plain's: "
                         f"{'; '.join(f'run {n} ' + (', '.join(lost) or 'none') for n, lost in enumerate(losses, 1))} (rule 4)")
            continue
        candidates.append(strategy)
    if not candidates:
        return "plain", notes + ["no candidate passes rules 1 to 4, so plain wins (rule 5)"]
    candidates.sort(key=lambda strategy: sum(worktree_cell(run, STAND_IN, fs, strategy)["median"] for run in runs))
    fastest = candidates[0]
    tied = [strategy for strategy in candidates
            if not holds([beats(span(worktree_cell(run, STAND_IN, fs, fastest)), span(worktree_cell(run, STAND_IN, fs, strategy)))
                          for run in runs])]
    winner = min(tied, key=COST_ORDER.index)
    notes.append(f"past rules 1 to 4: {', '.join(candidates)}; fastest {fastest}; tied with it: {', '.join(tied)}; "
                 f"the cheapest of those wins: {winner} (rule 5)")
    return winner, notes


def stale_text(runs, fs, strategy):
    found = []
    for repo in REPO_ORDER:
        counts = [row.get("stale_paths", 0) for run in runs for row in (worktree_cell(run, repo, fs, strategy) or {}).get("rows", [])
                  if "check_ok" in row]
        if counts:
            found.append(f"`{repo}` {max(counts)}")
    return ", ".join(found) or "none measured"


def failing_cells(runs, fs):
    return sorted({f"`{key[0]}` {key[2]}" for run in runs for key, cell in run["cells"].items()
                   if key[1] == fs and key[2] != "worktree" and key[4] == "stock"
                   and (cell.get("failed") or cell.get("failed_reps"))})


def score_cells(run, fs, winners):
    pairs = [(f"`{repo}` {task}", cell, run["cells"].get((repo, "ext4", task, strategy, variant)), 1, task != "install-cold")
             for (repo, cell_fs, task, strategy, variant), cell in run["cells"].items()
             if cell_fs == fs and variant == "stock" and task != "worktree"]
    if winners.get(fs) and winners.get("ext4"):
        pairs.append((f"`{STAND_IN}` worktree, {winners[fs]} against ext4's {winners['ext4']}",
                      worktree_cell(run, STAND_IN, fs, winners[fs]), worktree_cell(run, STAND_IN, "ext4", winners["ext4"]),
                      STAND_IN_WEIGHT, True))
    return {name: (cell, base, weight, scored) for name, cell, base, weight, scored in pairs
            if passed(cell) and passed(base) and not (cell["median"] < NOISE_FLOOR and base["median"] < NOISE_FLOOR)}


def score(run, fs, winners):
    scored = [(cell, base, weight) for cell, base, weight, counts in score_cells(run, fs, winners).values() if counts]
    if not scored:
        return None
    return math.exp(sum(weight * math.log(cell["median"] / base["median"]) for cell, base, weight in scored)
                    / sum(weight for _, _, weight in scored))


def big_losses(runs, fs, winners):
    per_run = [score_cells(run, fs, winners) for run in runs]
    found = []
    for name in sorted({name for found_cells in per_run for name in found_cells}):
        pairs = [found_cells.get(name) for found_cells in per_run]
        if holds([pair and beats(span(pair[1]), span(pair[0])) and pair[0]["median"] > BIG_LOSS * pair[1]["median"]
                  for pair in pairs]):
            found.append(f"{name}: " + ", ".join(f"{seconds(pair[0]['median'])} s against {seconds(pair[1]['median'])} s"
                                                 if pair else "missing" for pair in pairs))
    return found


def filesystems_in(runs):
    return [fs for fs in FILESYSTEMS if any(key[1] == fs for run in runs for key in run["cells"])]


def choose_filesystem(runs, judged=None):
    judged = judged or runs
    winners = {fs: worktree_winner(runs, fs, judged)[0] for fs in filesystems_in(judged)}
    if "ext4" not in winners or any(plain_wrong(judged, fs) for fs in winners) or failing_cells(judged, "ext4"):
        return None, winners
    passing = []
    for fs in ("xfs", "zfs"):
        scores = [score(run, fs, winners) for run in runs]
        if (fs in winners and not failing_cells(judged, fs) and None not in scores
                and holds([value <= CLEAR_GAIN for value in scores]) and not big_losses(runs, fs, winners)):
            passing.append(fs)
    if len(passing) == 2:
        zfs_lower = holds([score(run, "zfs", winners) < score(run, "xfs", winners) for run in runs])
        return ("zfs" if zfs_lower else "xfs"), winners
    return (passing[0] if passing else "ext4"), winners


def round_down(value):
    power = 10 ** math.floor(math.log10(value))
    return next(step * power for step in (5, 2, 1, 0.5) if step * power < value)


def round_up(value):
    power = 10 ** math.floor(math.log10(value))
    return next(step * power for step in (1, 2, 5, 10) if step * power > value)


def worktree_section(runs, fs):
    winner, notes = worktree_winner(runs, fs)
    per_run = [worktree_winner([run], fs, runs)[0] for run in runs]
    lines = [f"### {fs}", *[f"- {note}" for note in notes], f"- Winner: **{winner}**. Each run alone: {', '.join(map(str, per_run))}."]
    if winner:
        readies = [span(worktree_cell(run, STAND_IN, fs, winner)) for run in runs]
        lines.append(f"- `{STAND_IN}` ready time of {winner}: "
                     + "; ".join(f"run {n} {span_text(ready)}" for n, ready in enumerate(readies, 1)))
        lines.append(f"- Stale paths of {winner} (rule 7): {stale_text(runs, fs, winner)}.")
    disagree = len(runs) == 2 and len(set(per_run)) > 1
    if disagree:
        lines.append("- **The two runs disagree on this winner: a third run follows.**")
    return winner, disagree, "\n".join(lines)


def target_text(runs, fs, strategy):
    readies = [span(worktree_cell(run, STAND_IN, fs, strategy)) for run in runs]
    if None in readies:
        return f"no target: a `{STAND_IN}` {strategy} cell on {fs} is missing or failed"
    largest = max(ready["median"] for ready in readies)
    return (f"worktree target < {round_up(largest):g} s: {strategy}'s `{STAND_IN}` ready median on {fs}, "
            f"the larger run's {seconds(largest)} s, rounded up")


def runs_text(runs):
    return "\n".join(f"- Run {n}: {run['label']}" for n, run in enumerate(runs, 1))


def verdict_filesystem(runs):
    sections = [f"# Verdict: filesystem and worktree strategy", runs_text(runs),
                "## Worktree winner per filesystem (decisions plan, section 1, rules 1 to 5 and 7)"]
    disagreements = []
    for fs in filesystems_in(runs):
        _, disagree, text = worktree_section(runs, fs)
        sections.append(text)
        if disagree:
            disagreements.append(f"the {fs} worktree winner")
    chosen, winners = choose_filesystem(runs)
    rows = []
    for fs in filesystems_in(runs):
        scores = [score(run, fs, winners) for run in runs]
        failing = failing_cells(runs, fs)
        losses = big_losses(runs, fs, winners) if fs != "ext4" else []
        cells_scored = max(len(score_cells(run, fs, winners)) for run in runs)
        rows.append([fs, winners.get(fs), ", ".join(failing) or "none",
                     *[f"{value:.3f}" if value is not None else "n/a" for value in scores], cells_scored,
                     "; ".join(losses) or "none"])
    sections += ["## Filesystems (rules 1 to 6)",
                 "Score: geometric mean of each cell's median over ext4's, cold installs and cells where both medians are "
                 f"under {NOISE_FLOOR * 1000:.0f} ms left out, the `{STAND_IN}` worktree cell counted {STAND_IN_WEIGHT} times. "
                 f"A filesystem replaces ext4 only with no failing task cell, a score of at most {CLEAR_GAIN:.2f}, and no "
                 "big loss (ext4 beats it and its median is over 25% above ext4's), in both runs.",
                 table(["Filesystem", "Worktree winner", "Failing task cells (rule 1)",
                        *[f"Score, run {n}" for n in range(1, len(runs) + 1)], "Cells compared", "Big losses (rule 4)"], rows)]
    if "ext4" not in winners:
        sections.append("**The runs hold no ext4 cells**, so no filesystem is chosen: ext4 is the reference (rule 1).")
    if failing_cells(runs, "ext4"):
        sections.append("**ext4, the reference, has failing task cells**, so no filesystem is chosen. "
                        "Rerun them (rule 1) before deciding.")
    if any(plain_wrong(runs, fs) for fs in winners):
        sections.append("**Plain isn't correct on a filesystem**, so no filesystem is chosen. "
                        "Fix the rig or the repo profile first (rule 1).")
    per_run = [choose_filesystem([run], runs)[0] or "incomplete" for run in runs]
    if len(runs) == 2 and len(set(per_run)) > 1:
        disagreements.append("the filesystem")
    sections += ["## Decision", "\n".join([
        f"- Filesystem: **{chosen or 'incomplete'}**. Each run alone: {', '.join(per_run)}.",
        f"- Worktree pick (rule 3): **{winners[chosen]}**, {chosen}'s winner." if chosen
        else "- Worktree pick (rule 3): none, since no filesystem is chosen.",
        f"- {target_text(runs, chosen, winners[chosen]) if winners.get(chosen) else 'no target'}.",
        f"- Third run: {'**needed**, the runs disagree on ' + ' and '.join(disagreements) if disagreements else 'not needed'}."])]
    return "\n\n".join(sections) + "\n"


def stale(cell):
    return max((row.get("stale_paths", 0) for row in cell.get("rows", []) if "check_ok" in row), default=0)


def correctness(cell):
    return "failed" if not passed(cell) else "correct" if correct(cell) else "not correct"


def claim_text(stock, mine, measure):
    if stock is None or mine is None:
        return "missing"
    if measure == "correct":
        return f"{correctness(mine)}; stock {correctness(stock)}"
    text = f"{span_text(span(mine, measure))} against stock {span_text(span(stock, measure))}"
    return text + (f", {stale(mine)} stale" if measure == "check" else "")


def claim_rows(runs, fs, change):
    rows = []
    for claim in change["claims"]:
        if claim["fs"] not in (None, fs):
            continue
        key, measure = (claim["repo"], fs, claim["task"], claim["strategy"]), claim["measure"]
        pairs = [(run["cells"].get((*key, "stock")), run["cells"].get((*key, change["variant"]))) for run in runs]
        result, found = judge(pairs, claim["strategy"], measure)
        verdict = {"beats": "holds", "incomplete": "incomplete"}.get(result, "fails")
        if measure == "check" and any(mine and stale(mine) for stock, mine in pairs if reference_ok(stock, claim["strategy"])):
            verdict = "fails"
        elif result == "even" and measure != "correct" and len(runs) == 2 and "beats" in found:
            verdict = "runs disagree"
        rows.append([cell_name(claim["task"], claim["strategy"], measure), f"`{claim['repo']}`",
                     measure.replace("seconds", "beats").replace("check", "beats, 0 stale"),
                     *[claim_text(stock, mine, measure) for stock, mine in pairs], verdict])
    return rows


def loss_text(result, stock, mine, measure):
    if result == "slower":
        return f"slower: {span_text(span(mine, measure))} against stock {span_text(span(stock, measure))}"
    return {"bad reference": "stock failed or is not correct", "beats": "no slower", "even": "no slower"}.get(result, result)


def losses(runs, fs, change):
    variant = change["variant"]
    skip = change.get("skip_slower_on", {}).get(fs, [])
    keys = sorted({key[:4] for run in runs for key, cell in run["cells"].items()
                   if key[1] == fs and key[4] == variant and "skipped" not in cell and (key[2], key[3], key[0]) not in skip},
                  key=lambda key: (TASK_ORDER.index(key[2]), REPO_ORDER.index(key[0]), str(key[3])))
    slower, one_run, incomplete = [], [], []
    for repo, _, task, strategy in keys:
        for measure in ("seconds", "check") if task == "worktree" else ("seconds",):
            pairs = [(run["cells"].get((repo, fs, task, strategy, "stock")), run["cells"].get((repo, fs, task, strategy, variant)))
                     for run in runs]
            result, found = judge(pairs, strategy, measure)
            line = f"`{repo}` {cell_name(task, strategy, measure)}: " + "; ".join(
                f"run {n} {loss_text(each, stock, mine, measure)}" for n, (each, (stock, mine)) in enumerate(zip(found, pairs), 1))
            if result in ("fails", "slower"):
                slower.append(line)
            elif result == "incomplete":
                incomplete.append(line)
            elif "slower" in found:
                one_run.append(line)
    return slower, one_run, incomplete


def change_verdict(runs, fs, name, change):
    rows = claim_rows(runs, fs, change)
    slower, one_run, incomplete = losses(runs, fs, change)
    verdicts = {row[-1] for row in rows}
    if slower:
        verdict = "drop: a cell gets slower or fails (rule 2.2)"
    elif "fails" in verdicts:
        verdict = "drop: a claim fails (rule 2.1)"
    elif "incomplete" in verdicts or incomplete or not rows:
        verdict = "incomplete: a cell is missing, or its stock run failed or is not correct"
    elif "runs disagree" in verdicts:
        verdict = "third run needed: the runs disagree on a claim"
    else:
        verdict = "keep: hand to Phase 2" if change.get("phase") == 2 else "keep"
    text = [f"## {name} (variant `{change['variant']}`): {verdict}",
            table(["Claimed cell", "Repo", "Claim", *[f"Run {n}" for n in range(1, len(runs) + 1)], "Claim verdict"], rows),
            "Slower or failing cells (rule 2.2): " + ("; ".join(slower) if slower else "none") + ".",
            "Slower in one run only, so no slower: " + ("; ".join(one_run) if one_run else "none") + "."]
    if incomplete:
        text.append("A cell is missing, or a stock run failed or is not correct, so incomplete: " + "; ".join(incomplete) + ".")
    return verdict, "\n\n".join(text)


def only_filesystem(runs, fs):
    found = filesystems_in(runs)
    if fs:
        return fs
    if len(found) != 1:
        sys.exit(f"the runs hold {', '.join(found) or 'no filesystem'}: name one with --fs")
    return found[0]


def verdict_changes(runs, fs):
    fs = only_filesystem(runs, fs)
    sections = [f"# Verdict: tuning changes on {fs}", runs_text(runs)]
    summary, details = [], []
    for name, change in CHANGES.items():
        verdict, text = change_verdict(runs, fs, name, change)
        summary.append([name, f"`{change['variant']}`", verdict])
        details.append(text)
    return "\n\n".join([*sections, table(["Change", "Variant", "Verdict"], summary), *details]) + "\n"


def verdict_box(stock_runs, box_runs, fs):
    if len(stock_runs) != len(box_runs):
        sys.exit("give as many stock runs as box runs: box run N is compared with stock run N")
    fs = only_filesystem(box_runs, fs)
    modules = box_runs[0]["env"].get("box", {}).get("modules", [])
    tuned = defaultdict(list)
    for name, change in CHANGES.items():
        for claim in change["claims"]:
            if name in modules and claim["fs"] in (None, fs) and claim["strategy"] in (None, "plain"):
                tuned[(claim["repo"], claim["task"], claim["strategy"], claim["measure"])].append(name)
    keys = sorted({(key[0], key[2], key[3]) for run in stock_runs + box_runs for key in run["cells"]
                   if key[1] == fs and key[4] == "stock" and key[3] in (None, "plain")
                   and key[2] not in ("edit-check", "preview", "gate")}
                  | {key[:3] for key in tuned},
                  key=lambda key: (TASK_ORDER.index(key[1]), REPO_ORDER.index(key[0])))
    rows, problems = [], []
    for repo, task, strategy in keys:
        for measure in ("seconds", "check") if task == "worktree" else ("seconds",):
            pairs = [(stock["cells"].get((repo, fs, task, strategy, "stock")), box["cells"].get((repo, fs, task, strategy, "stock")))
                     for stock, box in zip(stock_runs, box_runs)]
            result, _ = judge(pairs, strategy, measure)
            verdict = {"beats": "beats", "even": "no slower", "slower": "slower", "fails": "slower",
                       "incomplete": "incomplete: a cell is missing, or stock failed or is not correct"}[result]
            claimed_by = tuned.get((repo, task, strategy, measure), [])
            name = cell_name(task, strategy, measure)
            if verdict not in ("beats", "no slower") or claimed_by and verdict != "beats":
                problems.append(f"`{repo}` {name}: {verdict}")
            rows.append([name, f"`{repo}`", *[span_text(span(stock, measure)) for stock, _ in pairs],
                         *[span_text(span(box, measure)) for _, box in pairs], ", ".join(claimed_by), verdict])
    n = range(1, len(box_runs) + 1)
    winner, disagree, worktree_text_ = worktree_section(box_runs, fs)
    sections = [f"# Verdict: the box against stock on {fs}", "Stock runs:", runs_text(stock_runs), "Box runs:",
                runs_text(box_runs), f"Box modules: {', '.join(modules) or 'none recorded'}.",
                "## Step 8's rig table",
                table(["Task", "Repo", *[f"Stock, run {i}" for i in n], *[f"Box, run {i}" for i in n], "Tuned by", "Verdict"], rows),
                "D1 " + ("holds: no cell is slower, and every tuned cell beats stock." if not problems
                         else "fails on: " + "; ".join(problems) + "."),
                "## Worktree strategy on the box (rule 3)", worktree_text_]
    if winner:
        sections.append(f"- {target_text(box_runs, fs, winner)}.")
    if any(key[3] == "hook" for run in box_runs for key in run["cells"]):
        sections.append(hook_section(box_runs, fs))
    return "\n\n".join(sections) + "\n"


def hook_section(runs, fs):
    rows = []
    for repo in REPO_ORDER:
        hooks = [worktree_cell(run, repo, fs, "hook") for run in runs]
        if not any(hooks):
            continue
        plains = [worktree_cell(run, repo, fs, "plain") for run in runs]
        rows.append([f"`{repo}`", *[("correct" if cell and correct(cell) else "NOT correct") for cell in hooks],
                     *[span_text(span(cell)) for cell in hooks],
                     *[span_text(span(cell)) if cell else "n/a" for cell in plains]])
    n = range(1, len(runs) + 1)
    readies = [span(worktree_cell(run, STAND_IN, fs, "hook")) for run in runs]
    if None in readies:
        line = f"`{STAND_IN}` hook: a cell is missing or failed, so the {HOOK_TARGET:g} s target fails"
    else:
        largest = max(ready["median"] for ready in readies)
        line = (f"`{STAND_IN}` hook ready median in the larger run: {seconds(largest)} s against {HOOK_TARGET:g} s, "
                + ("holds" if largest < HOOK_TARGET else "fails"))
    return "\n\n".join([f"## The hook strategy on {fs} (Phase 2, exit criterion 3)",
                         table(["Repo", *[f"Hook correct, run {i}" for i in n], *[f"Hook ready s, run {i}" for i in n],
                                *[f"Plain ready s, run {i}" for i in n]], rows),
                         f"- {line}."])


def verdict_hook(runs, fs):
    fs = only_filesystem(runs, fs)
    return "\n\n".join([f"# Verdict: the hook strategy on {fs}", runs_text(runs), hook_section(runs, fs)]) + "\n"


def verdict_browser(runs, fs):
    fs = only_filesystem(runs, fs)
    found = [run["cells"].get((TARGET_REPO, fs, "browser", None, "stock")) for run in runs]
    steps = [browser_steps([row for row in cell["rows"] if row.get("ok")]) if passed(cell) else {} for cell in found]
    names = list(dict.fromkeys(name for each in steps for name in each)) or ["drive"]
    labels = [f"{'box' if run['env']['args'].get('box') else 'stock'} {n}" for n, run in enumerate(runs, 1)]
    box_drives = [span(cell) for run, cell in zip(runs, found) if run["env"]["args"].get("box")]
    if box_drives and None not in box_drives:
        largest = max(drive["median"] for drive in box_drives)
        target = (f"browser target < {round_up(largest):g} s: the box's drive median in the larger box run, "
                  f"{seconds(largest)} s, rounded up")
    else:
        target = "no target: no box run passed every rep"
    return "\n\n".join([
        f"# Verdict: the browser drive on {fs}", runs_text(runs),
        table(["Step, median s (min to max)", *labels],
              [[name, *(span_text(spread_of(each.get(name, []))) for each in steps)] for name in names]),
        "\n".join(f"- Run {n}, {label}: " + ("every timed rep passed and named the page" if passed(cell)
                                              else "a timed rep failed or didn't name the page" if cell else "no browser cell")
                  for n, (label, cell) in enumerate(zip(labels, found), 1)),
        f"- {target}."]) + "\n"


def verdict_edit_check(runs, fs):
    fs = only_filesystem(runs, fs)
    n = range(1, len(runs) + 1)
    rows, verdicts, syntax = [], {}, []
    for repo in REPO_ORDER:
        cells = [run["cells"].get((repo, fs, "edit-check", None, "stock")) for run in runs]
        if not any(cells):
            continue
        found = [cell["rows"] if passed(cell) else [] for cell in cells]
        named = [edit_times(each, "edit_named_seconds") for each in found]
        places = {row["edit_named_in"] for each in found for row in each if row.get("ok") and not row.get("warmup")}
        syntax += [(times["median"], repo) for times in (edit_times(each, "edit_syntax_seconds") for each in found) if times]
        if not all(found):
            verdict = "incomplete: a cell is missing or a rep failed"
        elif places == {"nothing"}:
            verdict = "nothing names it: no check of the profile runs after this edit"
        else:
            largest = max(times["median"] for times in named)
            passes = max(times["median"] for times in (edit_times(each, "edit_pass_seconds") for each in found))
            if places == {"hook"} and largest < EDIT_TARGET:
                verdict = f"holds: {seconds(largest)} s in the larger run"
            elif places == {"hook"}:
                verdict = f"fails: {seconds(largest)} s in the larger run"
            else:
                verdict = (f"arrives as a note after {seconds(largest)} s in the larger run: its checks "
                           f"({found[0][-1]['edit_pass_checks']}) take {seconds(passes)} s")
        verdicts[repo] = verdict
        rows.append([f"`{repo}`", *[span_text(times) for times in named], *[named_in(each) for each in found],
                     *[span_text(edit_times(each, "edit_hook_seconds")) for each in found],
                     *[span_text(edit_times(each, "edit_syntax_seconds")) for each in found], verdict])
    groups = {start: [f"`{repo}`" for repo, verdict in verdicts.items() if verdict.startswith(start)]
              for start in ("holds", "arrives as a note", "nothing names it", "fails", "incomplete")}
    summary = "; ".join(f"{start} for {', '.join(repos)}" for start, repos in groups.items() if repos)
    slowest = max(syntax, default=None)
    syntax_line = (f"syntax errors: the largest median is {seconds(slowest[0])} s (`{slowest[1]}`), "
                   f"{'under' if slowest[0] < EDIT_TARGET else 'not under'} {EDIT_TARGET:g} s" if slowest
                   else "syntax errors: no rep passed")
    return "\n\n".join([
        f"# Verdict: check results after an edit on {fs}", runs_text(runs),
        table(["Repo", *[f"Error named s, run {i}" for i in n], *[f"Named in, run {i}" for i in n],
               *[f"Hook s, run {i}" for i in n], *[f"Syntax error named s, run {i}" for i in n],
               f"Against {EDIT_TARGET:g} s"], rows),
        f"- edit-check target < {EDIT_TARGET:g} s: {summary or 'no edit-check cell'}.\n- {syntax_line}."]) + "\n"


def verdict_preview(runs, fs):
    fs = only_filesystem(runs, fs)
    n = range(1, len(runs) + 1)
    rows, targets = [], []
    for repo in REPO_ORDER:
        cells = [run["cells"].get((repo, fs, "preview", None, "stock")) for run in runs]
        if not any(cells):
            continue
        found = [cell["rows"] if passed(cell) else [] for cell in cells]
        times = {field: [edit_times(each, field) for each in found] for field, _ in PREVIEW_TIMES}
        rows.append([f"`{repo}`", *[millis_text(spread) for field, _ in PREVIEW_TIMES for spread in times[field]],
                     ", ".join(dict.fromkeys(preview_urls(each) for each in found))])
        if repo == TARGET_REPO and all(found):
            for field, title in PREVIEW_TIMES[:2]:
                largest = max(spread["median"] for spread in times[field]) * 1000
                targets.append(f"- {title.removesuffix(' ms')} target < {round_up(largest):g} ms: `{TARGET_REPO}`'s median in the "
                               f"larger run, {largest:.0f} ms, rounded up.")
    return "\n\n".join([
        f"# Verdict: previews on {fs}", runs_text(runs),
        table(["Repo", *[f"{title} (min to max), run {i}" for _, title in PREVIEW_TIMES for i in n], "URL without its port"], rows),
        "\n".join(targets or [f"- no target: `{TARGET_REPO}` has no run where every rep passed."])]) + "\n"


def verdict_gate(runs, fs):
    fs = only_filesystem(runs, fs)
    found = [cell["rows"] if passed(cell) else [] for cell in (run["cells"].get((TARGET_REPO, fs, "gate", None, "stock")) for run in runs)]
    lines = [f"- no target: `{TARGET_REPO}` has no run where every rep passed."]
    if all(found):
        median = lambda field, pick: pick(edit_times(each, field)["median"] for each in found)
        added = lambda field: max(edit_times(each, field)["median"] - edit_times(each, "gate_direct_seconds")["median"]
                                  for each in found) * 1000
        lines = [f"- {title} target < {round_up(value):g} ms added: the larger run's median over the direct one's, "
                 f"{value:.2f} ms, rounded up." if value > 0 else
                 f"- {title}: no added time, so no target. In no run is the median over the direct one's."
                 for title, value in (("Passed-through connection", added("gate_passed_seconds")),
                                      ("Decrypted connection", added("gate_decrypted_seconds")))]
        lines += [f"- {title} target > {round_down(value):g} MiB/s: the smaller run's median, {value:.0f} MiB/s, rounded down."
                  for title, value in (("Download through a passed-through connection", median("gate_passed_rate", min) / MB),
                                       ("Download through a decrypted connection", median("gate_decrypted_rate", min) / MB))]
        memory = median("gate_memory", max) / MB
        lines.append(f"- The gate's idle memory target < {round_up(memory):g} MB: the larger run's median, {memory:.0f} MB, rounded up.")
        for name, loaded, unloaded in GATE_PAIRS:
            slower = all(beats(edit_times(each, unloaded), edit_times(each, loaded)) for each in found)
            lines.append(f"- A real {name} with the gate's table loaded: "
                         + ("slower: in every run each unloaded rep is faster than each loaded one."
                            if slower else "within the spread of the same with the table unloaded."))
    n = range(1, len(runs) + 1)
    return "\n\n".join([f"# Verdict: the gate on {fs}", runs_text(runs),
                         table(["Number, median (min to max)", *[f"Run {i}" for i in n]], gate_rows(found)),
                         "\n".join(lines)]) + "\n"


def verdict_main(argv):
    parser = argparse.ArgumentParser(prog="report.py verdict", description="Apply the speed-tuning plan's rules to two or "
                                     "three runs. A run is a folder, or folders joined by commas: a later folder's cells "
                                     "replace an earlier one's, so a rerun's result stands.")
    modes = parser.add_subparsers(dest="mode", required=True)
    filesystem = modes.add_parser("filesystem", help="stage 1a: the filesystem and each filesystem's worktree winner")
    filesystem.add_argument("runs", nargs="+")
    changes = modes.add_parser("changes", help="stage 1b: keep or drop each tuning change")
    changes.add_argument("runs", nargs="+")
    changes.add_argument("--fs")
    box = modes.add_parser("box", help="stage 3 against stage 1b: step 8's rig table and the box's worktree winner")
    box.add_argument("--stock", nargs="+", required=True)
    box.add_argument("--box", nargs="+", required=True)
    box.add_argument("--fs")
    hook = modes.add_parser("hook", help="Phase 2: the hook strategy's correctness and the stand-in repo's ready median against 5 s")
    hook.add_argument("runs", nargs="+")
    hook.add_argument("--fs")
    browser = modes.add_parser("browser", help="Phase 3: the browser drive's median per step, stock and box runs")
    browser.add_argument("runs", nargs="+")
    browser.add_argument("--fs")
    edit = modes.add_parser("edit-check", help="Phase 4: the time from an edit to the output that names its type error")
    edit.add_argument("runs", nargs="+")
    edit.add_argument("--fs")
    preview_mode = modes.add_parser("preview", help="Phase 5: the time tourikos-preview takes, and the first page through its URL")
    preview_mode.add_argument("runs", nargs="+")
    preview_mode.add_argument("--fs")
    gate_mode = modes.add_parser("gate", help="Phase 6: what the gate adds to a connection, a download, an install, and a clone")
    gate_mode.add_argument("runs", nargs="+")
    gate_mode.add_argument("--fs")
    args = parser.parse_args(argv)
    if args.mode == "filesystem":
        print(verdict_filesystem([load_run(spec) for spec in args.runs]), end="")
    elif args.mode == "changes":
        print(verdict_changes([load_run(spec) for spec in args.runs], args.fs), end="")
    elif args.mode == "hook":
        print(verdict_hook([load_run(spec) for spec in args.runs], args.fs), end="")
    elif args.mode == "browser":
        print(verdict_browser([load_run(spec) for spec in args.runs], args.fs), end="")
    elif args.mode == "edit-check":
        print(verdict_edit_check([load_run(spec) for spec in args.runs], args.fs), end="")
    elif args.mode == "preview":
        print(verdict_preview([load_run(spec) for spec in args.runs], args.fs), end="")
    elif args.mode == "gate":
        print(verdict_gate([load_run(spec) for spec in args.runs], args.fs), end="")
    else:
        print(verdict_box([load_run(spec) for spec in args.stock], [load_run(spec) for spec in args.box], args.fs), end="")


def main():
    if sys.argv[1:2] == ["verdict"]:
        verdict_main(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description="Summarize a rig run, or compare two runs, or apply the rules: "
                                     "report.py verdict --help.")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--compare", type=Path, help="another run folder to compare against")
    args = parser.parse_args()
    if args.compare:
        (args.run_dir / "compare.md").write_text(compare(args.compare, args.run_dir))
        print(f"-> {args.run_dir}/compare.md")
        return
    write(args.run_dir)
    print(f"-> {args.run_dir}/report.md")


if __name__ == "__main__":
    main()
