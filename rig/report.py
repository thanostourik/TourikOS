#!/usr/bin/env python3
import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

REPO_ORDER = ("site", "desktop-app", "next-web", "spring-api", "monorepo")
FILESYSTEMS = ("ext4", "xfs", "zfs")
STRATEGIES = ("plain", "reflink", "overlay", "zfs-clone")
BASELINE_TASKS = ("clone", "install-cold", "install-warm", "build", "typecheck", "test", "git-status", "start",
                  "start-desktop", "db-clone", "merge")
FS_TASKS = ("clone", "install-cold", "install-warm", "build", "git-status", "db-clone")
VARIANT_TASKS = (("eatmydata", "install-warm"), ("pg-nosync", "db-clone"), ("pg-nosync", "start"),
                 ("tmpfs-out", "build"))
NOISY_SHARE = 0.25
NOISY_SECONDS = 0.05
COMPARE_SHARE = 0.20
MB = 1 << 20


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
    verdict = "; ".join(problems) or ("ok" + (f", like base: {status}" if status else ""))
    stale = f", {first['stale_paths']} stale" if first.get("stale_paths") else ""
    return f"{text} / {seconds(first['check_seconds'])} ({verdict}{stale})"


def worktrees(found):
    rows = []
    for repo in repos_in(found):
        for strategy in STRATEGIES:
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
            cores = max(row["cpu_seconds"] / row["seconds"] for row in found if row["seconds"] > 0)
            lines.append([f"`{repo}`", name, f"{peak / MB:,.0f}", f"{largest / MB:,.0f}", f"{cpu:.1f}", f"{cores:.1f}"])
        if repo in postgres:
            lines.append([f"`{repo}`", "Postgres container", f"{postgres[repo] / MB:,.0f}", "", "", ""])
    return table(["Repo", "Task (ext4)", "memory.peak MB", "Largest process MB", "CPU s, median", "Cores, max"],
                 lines)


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


def main():
    parser = argparse.ArgumentParser(description="Summarize a rig run, or compare two runs.")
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
