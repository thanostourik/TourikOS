#!/usr/bin/env python3
import argparse
import json
import math
import os
import re
import statistics
import subprocess
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

UID = os.getuid()
APP_SLICE = Path(f"/sys/fs/cgroup/user.slice/user-{UID}.slice/user@{UID}.service/app.slice")
DOCKER_SLICE = Path("/sys/fs/cgroup/system.slice")
SCOPE_NAME = re.compile(r"t3code-([a-z]+)-[0-9a-f]+\.scope")
HARNESS_NAMES = {"claude", "codex", "opencode"}
MEMORY_STAT_KEYS = ("anon", "file", "shmem", "kernel")
CLOCK_TICKS = os.sysconf("SC_CLK_TCK")
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
DOCKER_EVERY = 60
PROGRESS_EVERY = 600
WINDOW = 60
BUSY_CORES = 0.1
SIZING_SESSIONS = (5, 10, 20)
MB = 1 << 20
PSS_FIELDS = (("pss", "Pss"), ("pss_anon", "Pss_Anon"), ("pss_file", "Pss_File"), ("pss_shmem", "Pss_Shmem"))


def read(path):
    try:
        return Path(path).read_text()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None


def keyed(text, separator=None):
    pairs = (line.split(separator, 1) for line in text.splitlines() if line.strip())
    return {key.strip(): value.split()[0] for key, value in pairs}


def cgroup_values(path: Path):
    stat = read(path / "memory.stat")
    cpu = read(path / "cpu.stat")
    current = read(path / "memory.current")
    peak = read(path / "memory.peak")
    if None in (stat, cpu, current, peak):
        return None
    memory = keyed(stat)
    return {
        "memory_current": int(current),
        "memory_peak": int(peak),
        **{key: int(memory[key]) for key in MEMORY_STAT_KEYS},
        "usage_usec": int(keyed(cpu)["usage_usec"]),
    }


def process(pid: int):
    stat = read(f"/proc/{pid}/stat")
    statm = read(f"/proc/{pid}/statm")
    if stat is None or statm is None:
        return None
    name = stat[stat.index("(") + 1 : stat.rindex(")")]
    fields = stat[stat.rindex(")") + 2 :].split()
    rollup = read(f"/proc/{pid}/smaps_rollup")
    pss = keyed(rollup, ":") if rollup else {}
    return {
        "pid": pid,
        "ppid": int(fields[1]),
        "name": name,
        "start": int(fields[19]),
        "cpu_s": (int(fields[11]) + int(fields[12])) / CLOCK_TICKS,
        "rss": int(statm.split()[1]) * PAGE_SIZE,
        **{key: int(pss[field]) * 1024 if field in pss else None for key, field in PSS_FIELDS},
    }


def cwd_of(pid: int):
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None


def members(cgroup: Path):
    values = cgroup_values(cgroup)
    pids = read(cgroup / "cgroup.procs")
    if values is None or pids is None:
        return None
    pids += "".join(read(child) or "" for child in cgroup.glob("*/cgroup.procs"))
    return values, [p for p in map(process, map(int, pids.split())) if p]


def session(scope: Path, worlds):
    found = members(scope)
    if found is None:
        return None
    values, procs = found
    own = {p["pid"] for p in procs}
    world_usage = {}
    for name, (world_values, world_procs) in worlds.items():
        if any(p["ppid"] in own for p in world_procs):
            values = {key: value + (0 if key == "usage_usec" else world_values[key]) for key, value in values.items()}
            world_usage[name] = world_values["usage_usec"]
            procs = procs + world_procs
    pid_set = {p["pid"] for p in procs}
    harness = min((p for p in procs if p["name"] in HARNESS_NAMES), key=lambda p: p["start"], default=None)
    return {
        "scope": scope.name,
        "harness": SCOPE_NAME.fullmatch(scope.name).group(1),
        "harness_pid": harness and harness["pid"],
        "cwd": harness and cwd_of(harness["pid"]),
        "launchers": sorted({p["ppid"] for p in procs if p["ppid"] not in pid_set}),
        **values,
        "world_usage": world_usage,
        "procs": procs,
    }


def host():
    meminfo = {key: int(value) * 1024 for key, value in keyed(read("/proc/meminfo"), ":").items()}
    cpu = [int(n) for n in read("/proc/stat").splitlines()[0].split()[1:]]
    idle = cpu[3] + cpu[4]
    return {
        "mem_total": meminfo["MemTotal"],
        "mem_available": meminfo["MemAvailable"],
        "swap_used": meminfo["SwapTotal"] - meminfo["SwapFree"],
        "cpu_busy_s": (sum(cpu[:8]) - idle) / CLOCK_TICKS,
    }


def docker_labels():
    try:
        output = subprocess.run(
            ["docker", "ps", "--no-trunc", "--format",
             '{{.ID}}\t{{.Image}}\t{{.Label "com.docker.compose.project.working_dir"}}'],
            capture_output=True, text=True, timeout=20, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    rows = (line.split("\t") for line in output.splitlines() if line)
    return {row[0]: {"image": row[1], "compose_dir": row[2] or None} for row in rows}


def containers(labels):
    found = []
    for scope in sorted(DOCKER_SLICE.glob("docker-*.scope")):
        values = cgroup_values(scope)
        if values is None:
            continue
        container_id = scope.name.removeprefix("docker-").removesuffix(".scope")
        found.append({"id": container_id, **labels.get(container_id, {}), **values})
    return found


def outside_harnesses(session_pids):
    count = 0
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and int(entry.name) not in session_pids:
            comm = read(entry / "comm")
            count += bool(comm and comm.strip() in HARNESS_NAMES)
    return count


def take_sample(labels):
    worlds = {path.name: w for path in APP_SLICE.rglob("tourikos-world-*.scope") if (w := members(path))}
    sessions = [s for s in (session(scope, worlds) for scope in sorted(APP_SLICE.rglob("t3code-*.scope"))) if s]
    session_pids = {p["pid"] for s in sessions for p in s["procs"]}
    launchers = sorted({pid for s in sessions for pid in s["launchers"]})
    return {
        "t": round(time.time(), 3),
        "host": host(),
        "sessions": sessions,
        "containers": containers(labels),
        "t3_server": [p for p in map(process, launchers) if p and p["name"] == "t3code"],
        "outside_harnesses": outside_harnesses(session_pids),
    }


def sample(hours, interval, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    start = time.time()
    end = start + hours * 3600
    labels, labels_at, progress_at, count = {}, 0.0, start, 0
    with (out / "samples.jsonl").open("a") as rows:
        while time.time() < end:
            now = time.time()
            if now - labels_at >= DOCKER_EVERY:
                labels, labels_at = docker_labels(), now
            record = take_sample(labels)
            rows.write(json.dumps(record) + "\n")
            rows.flush()
            count += 1
            if now - progress_at >= PROGRESS_EVERY or count == 1:
                progress_at = now
                when = datetime.now().isoformat(timespec="seconds")
                print(f"{when} {count} samples, {len(record['sessions'])} sessions live", flush=True)
            time.sleep(max(0.0, start + count * interval - time.time()))
    print(f"{count} samples -> {out}/samples.jsonl", flush=True)


def held(values):
    return values["anon"] + values["shmem"] + values["kernel"]


def cache(values):
    return values["file"] - values["shmem"]


def hosts_vm(session_sample):
    return any(p["name"].startswith("VBox") for p in session_sample["procs"])


def percentile(values, q):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)] if ordered else None


def mb(value):
    return "-" if value is None else f"{value / MB:,.0f}"


def given(value):
    return "-" if value is None else f"{value:g}"


def cores(value):
    return "-" if value is None else f"{value:.2f}"


def table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def windows(samples):
    anchors = [samples[0]] if samples else []
    for record in samples[1:]:
        if record["t"] - anchors[-1]["t"] >= WINDOW:
            anchors.append(record)
    return [(a, b) for a, b in zip(anchors, anchors[1:]) if b["t"] - a["t"] < 2 * WINDOW]


def usage_delta(a, b):
    before = a.get("world_usage", {})
    worlds = sum(usage - before.get(name, 0) for name, usage in b.get("world_usage", {}).items())
    return b["usage_usec"] - a["usage_usec"] + worlds


def session_cores(windows_list):
    result = []
    for a, b in windows_list:
        before = {s["scope"]: s for s in a["sessions"] if not hosts_vm(s)}
        seconds = b["t"] - a["t"]
        per_scope = {
            s["scope"]: usage_delta(before[s["scope"]], s) / 1e6 / seconds
            for s in b["sessions"]
            if s["scope"] in before and not hosts_vm(s)
        }
        result.append((a, b, per_scope))
    return result


def session_table(samples, measured):
    by_scope = defaultdict(list)
    for record in samples:
        for s in record["sessions"]:
            if not hosts_vm(s):
                by_scope[s["scope"]].append((record["t"], s))
    cores_by_scope = defaultdict(list)
    for _, _, per_scope in measured:
        for scope, value in per_scope.items():
            cores_by_scope[scope].append(value)
    rows = []
    for scope in sorted(by_scope, key=lambda name: -max(held(s) for _, s in by_scope[name])):
        seen = by_scope[scope]
        helds = [held(s) for _, s in seen]
        scope_cores = cores_by_scope[scope]
        busy = sum(value >= BUSY_CORES for value in scope_cores)
        rows.append((
            f"`{scope}`",
            f"{(seen[-1][0] - seen[0][0]) / 60:.0f}",
            mb(statistics.median(helds)), mb(percentile(helds, 0.9)), mb(max(helds)),
            mb(statistics.median(cache(s) for _, s in seen)),
            mb(seen[-1][1]["memory_peak"]),
            cores(statistics.median(scope_cores) if scope_cores else None),
            cores(percentile(scope_cores, 0.9)),
            cores(max(scope_cores, default=None)),
            f"{busy / len(scope_cores):.0%}" if scope_cores else "-",
        ))
    return table(
        ["Scope", "Seen min", "Held med MB", "Held p90 MB", "Held max MB", "Cache med MB",
         "memory.peak MB", "Cores med", "Cores p90", "Cores max", "Busy share"],
        rows,
    )


def vm_table(samples):
    by_scope = defaultdict(list)
    for record in samples:
        for s in record["sessions"]:
            if hosts_vm(s):
                by_scope[s["scope"]].append(s)
    rows = []
    for scope in sorted(by_scope):
        seen = by_scope[scope]
        vbox_rss = [sum(p["rss"] for p in s["procs"] if p["name"].startswith("VBox")) for s in seen]
        names = sorted({p["name"] for s in seen for p in s["procs"] if p["name"].startswith("VBox")})
        rows.append((f"`{scope}`", len(seen), ", ".join(names), mb(max(vbox_rss)),
                     mb(max(s["memory_current"] for s in seen)), mb(max(held(s) for s in seen))))
    if not rows:
        return "No session hosted VirtualBox processes."
    return table(["Scope", "Samples excluded", "Processes", "VBox RSS max MB",
                  "memory.current max MB", "Held max MB"], rows)


def harness_table(samples):
    pss = defaultdict(list)
    first, last, previous = {}, {}, {}
    session_cpu = defaultdict(float)
    for record in samples:
        for s in record["sessions"]:
            if hosts_vm(s):
                continue
            harness = next((p for p in s["procs"] if p["pid"] == s["harness_pid"]), None)
            if harness is None:
                continue
            if harness["pss"] is not None:
                pss[s["harness"]].append(harness["pss"])
            if s["scope"] in previous:
                session_cpu[s["scope"]] += usage_delta(previous[s["scope"]], s) / 1e6
            previous[s["scope"]] = s
            point = (harness["pid"], harness["cpu_s"])
            first.setdefault(s["scope"], point)
            last[s["scope"]] = (s["harness"], point)
    cpu = defaultdict(lambda: [0.0, 0.0])
    for scope, (kind, (pid, harness_s)) in last.items():
        start_pid, start_harness_s = first[scope]
        if pid == start_pid:
            cpu[kind][0] += harness_s - start_harness_s
            cpu[kind][1] += session_cpu[scope]
    rows = []
    for kind in sorted(pss):
        values = pss[kind]
        harness_s, session_s = cpu[kind]
        share = f"{harness_s / session_s:.0%}" if session_s else "-"
        rows.append((kind, mb(statistics.median(values)), mb(percentile(values, 0.9)), mb(max(values)), share))
    return table(["Harness", "PSS med MB", "PSS p90 MB", "PSS max MB", "Share of session CPU"], rows)


def children_table(samples, limit=10):
    by_name = defaultdict(list)
    scopes_by_name = defaultdict(set)
    for record in samples:
        for s in record["sessions"]:
            if hosts_vm(s):
                continue
            totals = defaultdict(int)
            for p in s["procs"]:
                if p["pid"] != s["harness_pid"] and p["pss"] is not None:
                    totals[p["name"]] += p["pss"]
            for name, total in totals.items():
                by_name[name].append(total)
                scopes_by_name[name].add(s["scope"])
    ranked = sorted(by_name, key=lambda name: (-max(by_name[name]), name))[:limit]
    rows = [
        (f"`{name}`", len(scopes_by_name[name]), mb(statistics.median(by_name[name])), mb(max(by_name[name])))
        for name in ranked
    ]
    return table(["Program", "Sessions", "PSS med MB (per session)", "PSS max MB"], rows)


def owner(container, sessions):
    compose_dir = container.get("compose_dir")
    if not compose_dir:
        return "unattributed"
    matches = [s for s in sessions if s["cwd"] and (compose_dir + "/").startswith(s["cwd"].rstrip("/") + "/")]
    return max(matches, key=lambda s: len(s["cwd"]))["scope"] if matches else "unattributed"


def container_table(samples):
    labels = {container["id"]: container for record in samples for container in record["containers"]
              if "image" in container}
    groups = defaultdict(list)
    for record in samples:
        for container in record["containers"]:
            container = {**labels.get(container["id"], {}), **container}
            key = (container.get("image", "unknown"), owner(container, record["sessions"]))
            groups[key].append(held(container))
    if not groups:
        return "No containers seen."
    rows = [
        (f"`{image}`", f"`{who}`", len(values), mb(statistics.median(values)), mb(max(values)))
        for (image, who), values in sorted(groups.items())
    ]
    return table(["Image", "Session", "Samples", "Held med MB", "Held max MB"], rows)


def distribution(values, show):
    if not values:
        return ["-", "-", "-"]
    return [show(statistics.median(values)), show(percentile(values, 0.9)), show(max(values))]


def host_series(samples, measured):
    live, total_held, held_per, cache_per, box_held = [], [], [], [], []
    for record in samples:
        sessions = [s for s in record["sessions"] if not hosts_vm(s)]
        box_held.append(sum(map(held, sessions)) + sum(map(held, record["containers"]))
                        + sum(p["pss"] or 0 for p in record["t3_server"]))
        if not sessions:
            continue
        live.append(len(sessions))
        total_held.append(sum(map(held, sessions)))
        held_per.append(total_held[-1] / len(sessions))
        cache_per.append(sum(map(cache, sessions)) / len(sessions))
    total_cores, cores_per, host_cores = [], [], []
    for a, b, per_scope in measured:
        host_cores.append((b["host"]["cpu_busy_s"] - a["host"]["cpu_busy_s"]) / (b["t"] - a["t"]))
        if per_scope:
            total_cores.append(sum(per_scope.values()))
            cores_per.append(total_cores[-1] / len(per_scope))
    return {
        "live": live,
        "total_held": total_held,
        "held_per": held_per,
        "cache_per": cache_per,
        "box_held": box_held,
        "total_cores": total_cores,
        "cores_per": cores_per,
        "host_cores": host_cores,
        "host_used": [r["host"]["mem_total"] - r["host"]["mem_available"] for r in samples],
        "swap_used": [r["host"]["swap_used"] for r in samples],
        "t3_server": [sum(p["pss"] or 0 for p in r["t3_server"]) for r in samples if r["t3_server"]],
        "outside": [r["outside_harnesses"] for r in samples],
    }


def count(value):
    return f"{value:.0f}"


def host_table(series):
    rows = [
        ("Live sessions", *distribution(series["live"], count)),
        ("Total held MB", *distribution(series["total_held"], mb)),
        ("Held per live session MB", *distribution(series["held_per"], mb)),
        ("Cache per live session MB", *distribution(series["cache_per"], mb)),
        ("Sessions, containers, and T3 server held MB", *distribution(series["box_held"], mb)),
        ("Total session cores", *distribution(series["total_cores"], cores)),
        ("Cores per live session", *distribution(series["cores_per"], cores)),
        ("Host memory used MB", *distribution(series["host_used"], mb)),
        ("Host swap used MB", *distribution(series["swap_used"], mb)),
        ("Host busy cores", *distribution(series["host_cores"], cores)),
        ("T3 server PSS MB", *distribution(series["t3_server"], mb)),
        ("Harnesses outside T3", *distribution(series["outside"], count)),
    ]
    return table(["Measure", "Median", "p90", "Max"], rows)


def sizing(series, os_mb, task_peak_mb, task_cores):
    if not series["held_per"] or not series["cores_per"]:
        return "Not enough samples for sizing."
    held_p95 = percentile(series["held_per"], 0.95)
    cache_median = statistics.median(series["cache_per"])
    cores_p95 = percentile(series["cores_per"], 0.95)
    cores_median = statistics.median(series["cores_per"])
    t3_server = percentile(series["t3_server"], 0.95) or 0
    fixed = t3_server + (os_mb or 0) * MB + (task_peak_mb or 0) * MB
    rows = []
    for n in SIZING_SESSIONS:
        ram = fixed + n * held_p95
        core_count = max(n * cores_p95, (task_cores or 0) + n * cores_median)
        rows.append((n, f"{ram / (1 << 30):.1f}", f"{(ram + n * cache_median) / (1 << 30):.1f}", f"{core_count:.1f}"))
    missing = [name for name, value in
               (("OS (`--os-mb`)", os_mb), ("one heavy task's peak (`--task-peak-mb`)", task_peak_mb),
                ("the rig's most parallel task (`--task-cores`)", task_cores)) if value is None]
    notes = [
        f"- Held per live session, p95: {mb(held_p95)} MB. Cache per live session, median: {mb(cache_median)} MB.",
        f"- Cores per live session: p95 {cores(cores_p95)}, median {cores(cores_median)}.",
        f"- T3 server PSS, p95: {mb(t3_server)} MB. OS: {given(os_mb)} MB. "
        f"Heavy task peak: {given(task_peak_mb)} MB. "
        f"Heavy task cores: {given(task_cores)}.",
        "- RAM(N) = OS + T3 server + N × held p95 + heavy task peak. Comfortable adds N × cache median.",
        "- Cores(N) = max(N × cores p95, heavy task cores + N × cores median).",
    ]
    if missing:
        notes.append(f"- Missing, so left out of the totals: {', '.join(missing)}.")
    most_live = max(series["live"])
    ram_most_live = fixed + most_live * held_p95
    box_most = (os_mb or 0) * MB + max(series["box_held"])
    notes.append(f"- Sanity check: RAM({most_live}) is {mb(ram_most_live)} MB. The most the box's own parts held at once "
                 f"(OS, T3 server, sessions, containers) was {mb(box_most)} MB, so the check "
                 f"{'passes' if ram_most_live >= box_most else 'fails'}.")
    return table(["Sessions", "RAM GB", "Comfortable RAM GB", "Cores"], rows) + "\n\n" + "\n".join(notes)


def report(samples, os_mb, task_peak_mb, task_cores):
    if not samples:
        return "# Session meter report\n\nNo samples.\n"
    measured = session_cores(windows(samples))
    series = host_series(samples, measured)
    first = datetime.fromtimestamp(samples[0]["t"], timezone.utc).isoformat(timespec="seconds")
    last = datetime.fromtimestamp(samples[-1]["t"], timezone.utc).isoformat(timespec="seconds")
    scopes = {s["scope"] for r in samples for s in r["sessions"]}
    return "\n\n".join([
        "# Session meter report",
        f"{len(samples):,} samples from {first} to {last}, {len(scopes)} session scopes, "
        f"{len(measured)} one-minute windows. Held = anon + shmem + kernel. Cache = file − shmem. "
        f"Busy = at least {BUSY_CORES} cores in a window. Samples of a session while it hosts VirtualBox "
        "processes are left out of every table except the VirtualBox one.",
        "## Per session",
        session_table(samples, measured),
        "## Sessions hosting VirtualBox (excluded)",
        vm_table(samples),
        "## Harness and children",
        harness_table(samples),
        "### Children by program, top 10 by peak",
        children_table(samples),
        "## Containers",
        container_table(samples),
        "## Whole host",
        host_table(series),
        "## Sizing",
        sizing(series, os_mb, task_peak_mb, task_cores),
    ]) + "\n"


def load(path: Path):
    with path.open() as rows:
        return [json.loads(line) for line in rows if line.strip()]


def main():
    parser = argparse.ArgumentParser(description="Measure the RAM and CPU of each agent session.")
    commands = parser.add_subparsers(dest="command", required=True)
    sampler = commands.add_parser("sample", help="append one sample of every agent session per interval")
    sampler.add_argument("--hours", type=float, default=4)
    sampler.add_argument("--interval", type=float, default=5)
    sampler.add_argument("--out", type=Path, default=Path(".plans/scratch/meter"))
    reporter = commands.add_parser("report", help="summarize samples into report.md")
    reporter.add_argument("--in", dest="source", type=Path, default=Path(".plans/scratch/meter"))
    reporter.add_argument("--os-mb", type=float)
    reporter.add_argument("--task-peak-mb", type=float)
    reporter.add_argument("--task-cores", type=float)
    args = parser.parse_args()
    if args.command == "sample":
        sample(args.hours, args.interval, args.out)
        return
    samples = load(args.source / "samples.jsonl")
    (args.source / "report.md").write_text(report(samples, args.os_mb, args.task_peak_mb, args.task_cores))
    print(f"{len(samples):,} samples -> {args.source}/report.md")


if __name__ == "__main__":
    main()
