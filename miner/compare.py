#!/usr/bin/env python3
import argparse
import hashlib
import json
import statistics
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from causes import ENVIRONMENT_CAUSES, OTHER, SUBCAUSES, claim_of, classify, subcause
from mine import WAITING, Call, minutes, table

ENOUGH_PREDICTED = 3
FLAG_FAILED = 3
FLAG_RATIO = 2
POLLING_FAMILIES = {"wait loop", "sleep"}
CONDITION_WAIT_FAMILIES = {"tourikos-wait", "tourikos-job start"}
TIME_SINK_LIMIT = 20
SAMPLE_ERROR = 300


def load(path: Path):
    calls = [Call(**json.loads(line)) for line in path.open()]
    for call in calls:
        if call.failed:
            call.cause, call.kind = classify(call)
            call.subcause = subcause(call)
    return calls


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def miner_commit():
    miner_dir = str(Path(__file__).parent)
    head = subprocess.run(["git", "-C", miner_dir, "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    changes = subprocess.run(
        ["git", "-C", miner_dir, "status", "--porcelain", "--", "."], capture_output=True, text=True
    )
    return (head.stdout.strip() or "unknown") + (" plus uncommitted changes" if changes.stdout.strip() else "")


def sessions_of(calls):
    return {(call.harness, call.session) for call in calls}


def window(calls):
    starts = [call.start for call in calls if call.start]
    if not starts:
        return "none"
    first, last = (
        datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds") for t in (min(starts), max(starts))
    )
    return f"{first} to {last}"


def describe(name, path: Path, calls):
    by_harness = defaultdict(list)
    for call in calls:
        by_harness[call.harness].append(call)
    parts = ", ".join(
        f"{h} {len(group):,} calls in {len(sessions_of(group)):,} sessions" for h, group in sorted(by_harness.items())
    )
    return (
        f"- {name}: `{path.name}`, SHA-256 `{sha256(path)}`\n"
        f"  - Window {window(calls)}: {len(calls):,} calls in {len(sessions_of(calls)):,} sessions ({parts})."
    )


def environment_failures(calls):
    groups = defaultdict(list)
    for call in calls:
        if call.failed and call.kind == "environment":
            groups[(call.cause, call.subcause)].append(call)
    return groups


def harness_counts(calls):
    counts = defaultdict(int)
    for call in calls:
        counts[call.harness] += 1
    return counts


def predicted(before_group, before_counts, after_counts):
    failed = defaultdict(int)
    for call in before_group:
        failed[call.harness] += 1
    return sum(n / before_counts[h] * after_counts[h] for h, n in failed.items() if before_counts[h])


def verdict(claim, predicted_count, after_failed):
    if claim == "none":
        return ""
    if after_failed:
        return "not fixed"
    return "fixed" if predicted_count >= ENOUGH_PREDICTED else "not enough data"


def flagged(predicted_count, before_failed, after_failed):
    return (after_failed >= FLAG_FAILED and after_failed > FLAG_RATIO * predicted_count) or (
        before_failed == 0 and after_failed > 0
    )


def sub_cause_rows(before, after):
    declared = [
        (cause, name) for cause in ENVIRONMENT_CAUSES for name in [rule[0] for rule in SUBCAUSES.get(cause, [])]
    ]
    observed = set(before["failures"]) | set(after["failures"])
    others = [(cause, OTHER) for cause in ENVIRONMENT_CAUSES if (cause, OTHER) in observed]
    keys = declared + others
    before_counts, after_counts = before["calls"], after["calls"]
    rows = []
    for cause, name in keys:
        before_group = before["failures"].get((cause, name), [])
        after_group = after["failures"].get((cause, name), [])
        claim = claim_of(cause, name)
        expected = predicted(before_group, before_counts, after_counts)
        rows.append(
            {
                "cause": cause,
                "name": name,
                "claim": claim,
                "before": before_group,
                "after": after_group,
                "predicted": expected,
                "verdict": verdict(claim, expected, len(after_group)),
                "flagged": flagged(expected, len(before_group), len(after_group)),
            }
        )
    rows.sort(key=lambda row: (row["claim"] == "none", -len(row["before"]), row["cause"], row["name"]))
    return rows


def sub_cause_table(rows):
    return table(
        [
            "Cause",
            "Sub-cause",
            "Claimed by",
            "Before: failed",
            "Before: retry turns",
            "Predicted",
            "After: failed",
            "After: retry turns",
            "Verdict",
        ],
        [
            (
                row["cause"],
                row["name"],
                row["claim"],
                len(row["before"]),
                sum(c.retry_turns for c in row["before"]),
                f"{row['predicted']:.1f}",
                len(row["after"]),
                sum(c.retry_turns for c in row["after"]),
                row["verdict"],
            )
            for row in rows
        ],
    )


def flagged_table(rows):
    flagged_rows = [row for row in rows if row["flagged"]]
    return table(
        ["Cause", "Sub-cause", "Before: failed", "Predicted", "After: failed"],
        [
            (row["cause"], row["name"], len(row["before"]), f"{row['predicted']:.1f}", len(row["after"]))
            for row in flagged_rows
        ],
    )


def sandbox_label(call):
    return call.sandbox or "unknown"


def sandbox_table(before_calls, after_calls):
    rows = []
    for name, calls in (("before", before_calls), ("after", after_calls)):
        codex = [call for call in calls if call.harness == "codex"]
        for mode in sorted({sandbox_label(call) for call in codex}):
            in_mode = [call for call in codex if sandbox_label(call) == mode]
            failed = [call for call in in_mode if call.failed and call.kind == "environment"]
            blocked = sum(1 for call in failed if (call.cause, call.subcause) == ("permission denied", "Codex sandbox"))
            read_only = sum(1 for call in failed if call.cause == "read-only filesystem")
            rows.append((name, mode, f"{len(in_mode):,}", blocked, read_only))
    return table(["Set", "Codex sandbox mode", "Codex calls", "Codex sandbox", "Read-only filesystem"], rows)


def time_sinks(calls):
    groups = defaultdict(list)
    for call in calls:
        if call.duration is not None and not WAITING.search(call.tool):
            groups[call.family].append(call.duration)
    return groups


def time_sink_table(before_calls, after_calls):
    before, after = time_sinks(before_calls), time_sinks(after_calls)
    before_total = sum(sum(durations) for durations in before.values())
    after_total = sum(sum(durations) for durations in after.values())

    def share(durations, total):
        return f"{100 * sum(durations) / total:.1f}%" if durations and total else "-"

    def median(durations):
        return f"{statistics.median(durations):.1f}" if durations else "-"

    ranked = sorted(after, key=lambda name: (-sum(after[name]), name))[:TIME_SINK_LIMIT]
    rows = [
        (
            f"`{name}`",
            f"{len(after[name]):,}",
            minutes(sum(after[name])),
            share(after[name], after_total),
            median(after[name]),
            share(before.get(name), before_total),
            median(before.get(name)),
        )
        for name in ranked
    ]
    polling_before = sum(sum(before.get(name, [])) for name in POLLING_FAMILIES)
    polling_after = sum(sum(after.get(name, [])) for name in POLLING_FAMILIES)
    polling = (
        f"Polling (`sleep` and wait loops) share of tool time: before "
        f"{100 * polling_before / before_total if before_total else 0:.1f}%, after "
        f"{100 * polling_after / after_total if after_total else 0:.1f}%. "
        f"Tool time: before {minutes(before_total)} min, after {minutes(after_total)} min."
    )
    waits = [name for name in sorted(CONDITION_WAIT_FAMILIES) if name in after]
    if waits and after_total:
        polling += (
            f" Waits on a condition ({', '.join(f'`{name}`' for name in waits)}), which are not polling: after "
            f"{100 * sum(sum(after[name]) for name in waits) / after_total:.1f}%."
        )
    headers = [
        "Family",
        "After: calls",
        "After: min",
        "After: share",
        "After: median s",
        "Before: share",
        "Before: median s",
    ]
    return table(headers, rows) + "\n\n" + polling


def samples(rows):
    parts = []
    for row in rows:
        if row["claim"] == "none" or not row["after"]:
            continue
        parts.append(f"### {row['cause']}: {row['name']}")
        for call in sorted(row["after"], key=lambda c: (c.harness, c.session, c.start)):
            when = datetime.fromtimestamp(call.start, timezone.utc).isoformat(timespec="seconds")
            snippet = call.error[-SAMPLE_ERROR:].replace("```", "'''")
            parts.append(
                f"- {call.harness} `{call.session}` {when} `{call.family}`\n\n"
                f"```\n{call.command[:200]}\n---\n{snippet}\n```"
            )
    return "\n\n".join(parts) if parts else "No claimed sub-cause failed in the after-set."


def summarize(calls):
    return {"calls": harness_counts(calls), "failures": environment_failures(calls)}


def report(before_path, after_path, before_calls, after_calls):
    rows = sub_cause_rows(summarize(before_calls), summarize(after_calls))
    sections = [
        "# Before and after comparison",
        "## Inputs",
        f"Miner commit `{miner_commit()}`.\n\n"
        + describe("Before", before_path, before_calls)
        + "\n"
        + describe("After", after_path, after_calls),
        "## Sub-causes",
        "Environment failures only. Predicted: the failed calls the before-set's rate per harness gives at the "
        "after-set's calls. Verdicts are for claimed rows only.",
        sub_cause_table(rows),
        "### Codex sandbox modes",
        sandbox_table(before_calls, after_calls),
        "## Flagged",
        "Environment sub-causes with 3 or more failed calls after and more than twice their predicted count, "
        "or none before and some after.",
        flagged_table(rows),
        "## Time sinks",
        f"The {TIME_SINK_LIMIT} command families with the most after-set tool time. For information only.",
        time_sink_table(before_calls, after_calls),
        "## Samples",
        samples(rows),
    ]
    return "\n\n".join(sections) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Compare the before-set and the after-set per sub-cause.")
    parser.add_argument("before", type=Path, help="calls.jsonl of the before-set")
    parser.add_argument("after", type=Path, help="calls.jsonl of the after-set")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    before_calls, after_calls = load(args.before), load(args.after)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "compare.md").write_text(report(args.before, args.after, before_calls, after_calls))
    print(f"-> {args.out}/compare.md")


if __name__ == "__main__":
    main()
