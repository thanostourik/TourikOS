#!/usr/bin/env python3
import argparse
import difflib
import json
import re
import shlex
import statistics
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from causes import GATE_REFUSAL, QUICK, claim_of, classify, subcause

HOME = Path.home()
CLAUDE_DIR = HOME / ".claude" / "projects"
CODEX_DIR = HOME / ".codex" / "sessions"
ERROR_LIMIT = 2000
RETRY_WINDOW = 5
IDLE_LIMIT = 600
MODEL_TURN = 1.0
SIMILARITY = 0.6
ERROR_WORDS = re.compile(r"(?i)error|denied|not found|fatal|fail|cannot|no such|refused|killed")
SPAWN_FAILURE = re.compile(r"exec_command failed|failed to parse function arguments")
FILE_TOOLS = {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch"}
CUT = re.compile(r"\d+ tokens truncated|\[\d+ characters truncated\]|Warning: truncated output \(")
OUTPUT_FILTER = re.compile(r"\s*(?:2>&1\s*)?(?:\|\s*(?:tail|head|grep|rg|sed|awk|wc|cut|tee)\b|>\s*[^&\s])")
RERUN_WINDOW = 4
THREAD_WORLD = re.compile(r"""exec /usr/local/lib/tourikos/world/thread \S+ "\$0" 3<<'(\w+)'\n(.*)\n\1\s*""", re.S)
EXEC_COMMAND = re.compile(r"""exec_command\(\s*\{\s*["']?cmd["']?\s*:\s*("(?:[^"\\]|\\.)*"|`[^`]*`)""")


@dataclass
class Call:
    harness: str
    session: str
    project: str
    start: float
    tool: str
    command: str
    duration: float | None
    exit_code: int | None
    failed: bool | None
    error: str
    family: str = ""
    cause: str = ""
    kind: str = ""
    retry_turns: int = 0
    time_lost: float = 0.0
    in_chain: bool = False
    steps: list[str] = field(default_factory=list)
    subcause: str = ""
    sandbox: str = ""
    long_output: str = ""


def epoch(iso: str):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def instant(text: str):
    moment = datetime.fromisoformat(text)
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def excerpt(text: str):
    if len(text) <= ERROR_LIMIT:
        return text
    middle = text[ERROR_LIMIT // 2 : -ERROR_LIMIT // 2]
    error_lines = [line[:200] for line in middle.splitlines() if ERROR_WORDS.search(line)][:20]
    refusals = [
        match.group()
        for match in GATE_REFUSAL.finditer(text)
        if match.end() > ERROR_LIMIT // 2 and match.start() < len(text) - ERROR_LIMIT // 2
    ][:20]
    return "\n[...]\n".join([text[: ERROR_LIMIT // 2], *refusals, *error_lines, text[-ERROR_LIMIT // 2 :]])


def long_output(output: str):
    if CUT.search(output):
        return "cut"
    return "saved to a file" if "<persisted-output>" in output else ""


def parse_claude(path: Path, seen: set[str]):
    pending = {}
    session = str(path.relative_to(CLAUDE_DIR))
    for line in path.open(encoding="utf-8", errors="replace"):
        if '"tool_use' not in line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if record.get("type") not in ("assistant", "user"):
            continue
        message = record.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), list):
            continue
        for block in message["content"]:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                pending[block["id"]] = (record, block)
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in pending:
                if block["tool_use_id"] in seen:
                    continue
                seen.add(block["tool_use_id"])
                use_record, use = pending.pop(block["tool_use_id"])
                yield claude_call(session, use_record, use, record, block)


def claude_call(session, use_record, use, result_record, result):
    tool = use["name"]
    tool_input = use.get("input") or {}
    if tool == "Bash":
        command = tool_input.get("command", "")
    elif tool in FILE_TOOLS:
        command = tool_input.get("file_path") or tool_input.get("notebook_path", "")
    else:
        command = ""
    output = text_of(result.get("content"))
    exit_match = re.match(r"Exit code (\d+)", output)
    start = epoch(use_record["timestamp"])
    failed = bool(result.get("is_error"))
    return Call(
        harness="claude",
        session=session,
        project=use_record.get("cwd", ""),
        start=start,
        tool=tool,
        command=command,
        duration=max(0.0, epoch(result_record["timestamp"]) - start),
        exit_code=int(exit_match.group(1)) if exit_match else (0 if tool == "Bash" and not failed else None),
        failed=failed,
        error=excerpt(output) if failed or GATE_REFUSAL.search(output) else "",
        long_output=long_output(output) if tool == "Bash" else "",
    )


def codex_output(raw):
    if isinstance(raw, list):
        return text_of(raw)
    if isinstance(raw, str) and raw.startswith('{"output"'):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return raw
        exit_code = (parsed.get("metadata") or {}).get("exit_code")
        return f"Exit code: {exit_code}\n{parsed.get('output', '')}"
    return raw if isinstance(raw, str) else str(raw)


def header_number(pattern, text, cast=float):
    match = re.search(pattern, text.split("\nOutput:", 1)[0])
    return cast(match.group(1)) if match else None


def parse_codex(path: Path):
    turns = []
    for call in codex_calls(path, turns):
        index = bisect_right(turns, call.start, key=lambda turn: turn[0])
        call.sandbox = turns[index - 1][1] if index else ""
        yield call


def codex_calls(path: Path, turns: list[tuple[float, str]]):
    records = []
    for line in path.open(encoding="utf-8", errors="replace"):
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    session = str(path.relative_to(CODEX_DIR))
    project = ""
    items = {}
    calls = {}
    outputs = {}
    for record in records:
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if record.get("type") == "session_meta":
            project = payload.get("cwd", "")
        elif record.get("type") == "turn_context" and "timestamp" in record:
            policy = payload.get("sandbox_policy")
            turns.append((epoch(record["timestamp"]), policy.get("type", "") if isinstance(policy, dict) else ""))
        elif kind == "item_completed":
            item = payload.get("item", {})
            if item.get("type") in ("CommandExecution", "McpToolCall", "FileChange"):
                items[item["id"]] = (payload, item)
        elif kind in ("function_call", "custom_tool_call"):
            calls[payload["call_id"]] = (record, payload)
        elif kind in ("function_call_output", "custom_tool_call_output"):
            outputs[payload["call_id"]] = (record, codex_output(payload.get("output")))

    has_commands = any(item.get("type") == "CommandExecution" for _, item in items.values())
    for payload, item in items.values():
        yield codex_item_call(session, project, payload, item)

    open_processes = {}
    for call_id, (record, payload) in calls.items():
        if call_id in items or call_id not in outputs:
            continue
        name = payload.get("name", "")
        output_record, output = outputs[call_id]
        start = epoch(record["timestamp"])
        elapsed = max(0.0, epoch(output_record["timestamp"]) - start)
        wall = header_number(r"Wall time:? ([\d.]+) seconds", output)
        arguments = payload.get("arguments") or payload.get("input") or ""
        if name == "wait" and has_commands:
            continue
        patch_failed = output.startswith("Script failed") and "apply_patch" in output[:300]
        if name == "exec" and has_commands and not patch_failed:
            continue
        if name in ("write_stdin", "wait"):
            continue_process(open_processes, arguments, output, wall if wall is not None else elapsed)
            continue
        call = Call("codex", session, project, start, name, "", wall if wall is not None else elapsed, None, False, "")
        if name == "exec_command":
            call.tool = "shell"
            call.command = json_field(arguments, "cmd")
            call.long_output = long_output(output)
            running = header_number(r"Process running with session ID (\d+)", output, int)
            if running is not None:
                open_processes[("session", running)] = call
            set_exit(call, header_number(r"Process exited with code (-?\d+)", output, int), output)
            if call.exit_code is None:
                call.failed = None
            if running is None and call.exit_code is None and re.match(SPAWN_FAILURE, output):
                call.failed, call.error = True, excerpt(output)
        elif name == "exec" and patch_failed:
            call.tool, call.command = "apply_patch", patched_files(arguments, project)
            finish_script(call, output)
        elif name == "exec":
            commands = EXEC_COMMAND.findall(arguments)
            nested = re.findall(r"tools\.(\w+)", arguments)
            if not commands and "exec_command" not in nested:
                if "write_stdin" in nested:
                    continue_process(open_processes, arguments, output, call.duration)
                    continue
                if not nested or (nested[0] == "apply_patch" and not output.startswith("Script failed")):
                    continue
                call.tool = nested[0]
                call.command = patched_files(arguments, project) if call.tool == "apply_patch" else ""
                finish_script(call, output)
                yield call
                continue
            call.tool = "shell"
            call.command = decode_js_string(commands[0]) if commands else ""
            call.long_output = long_output(output)
            cell = header_number(r"Script running with cell ID (\d+)", output, int)
            if cell is not None:
                open_processes[("cell", cell)] = call
            process = re.search(r'"session_id":\s*(\d+)|Process running with session ID (\d+)', output)
            if process:
                open_processes[("session", int(process.group(1) or process.group(2)))] = call
            finish_script(call, output)
        elif name == "apply_patch":
            call.command = patched_files(arguments, project)
            exit_code = header_number(r"Exit code: (\d+)", output, int)
            failed = "verification failed" in output[:200] or bool(exit_code)
            call.exit_code, call.failed, call.error = exit_code, failed, excerpt(output) if failed else ""
        yield call


def codex_item_call(session, project, payload, item):
    started = payload.get("started_at_ms")
    completed = payload.get("completed_at_ms")
    item_duration = item.get("duration")
    if started and completed:
        duration = (completed - started) / 1000
    elif isinstance(item_duration, dict):
        duration = item_duration.get("secs", 0) + item_duration.get("nanos", 0) / 1e9
    else:
        duration = None
    if started:
        start = started / 1000
    else:
        start = completed / 1000 - (duration or 0.0) if completed else 0.0
    if item["type"] == "CommandExecution":
        command = item.get("command", "")
        if isinstance(command, list):
            command = command[-1]
        exit_code = item.get("exit_code")
        exit_code = int(exit_code) if exit_code is not None else None
        failed = item.get("status") == "failed" or bool(exit_code)
        output = item.get("aggregated_output", "")
        error = excerpt(output) if failed or GATE_REFUSAL.search(output) else ""
        call = Call("codex", session, project, start, "shell", command, duration, exit_code, failed, error)
        call.long_output = long_output(item.get("aggregated_output", ""))
        return call
    if item["type"] == "McpToolCall":
        tool = f"mcp__{item.get('server', '')}__{item.get('tool', '')}"
        failed = item.get("status") == "failed"
        error = excerpt(str(item.get("error") or item.get("result") or "")) if failed else ""
        return Call("codex", session, project, start, tool, "", duration, None, failed, error)
    failed = item.get("status") != "completed"
    error = excerpt(str(item.get("stdout") or item.get("stderr") or "")) if failed else ""
    changes = item.get("changes")
    paths = " ".join(sorted({relative(path, project) for path in changes})) if isinstance(changes, dict) else ""
    return Call("codex", session, project, start, "apply_patch", paths, duration, None, failed, error)


def json_field(arguments, field):
    try:
        return str(json.loads(arguments).get(field, ""))
    except (json.JSONDecodeError, AttributeError):
        return ""


def decode_js_string(literal):
    if literal.startswith("`"):
        return literal[1:-1]
    try:
        return json.loads(literal)
    except json.JSONDecodeError:
        return literal[1:-1]


def set_exit(call, exit_code, output):
    call.exit_code = exit_code
    call.failed = bool(exit_code)
    call.error = excerpt(output) if exit_code or GATE_REFUSAL.search(output) else ""


def finish_script(call, output):
    exit_codes = [
        int(code)
        for code in re.findall(r'"exit_code":(-?\d+)|Process exited with code (-?\d+)', output)
        for code in code
        if code
    ]
    if output.startswith("Script failed"):
        call.failed, call.error = True, excerpt(output)
    elif exit_codes:
        set_exit(call, next((code for code in exit_codes if code), 0), output)
    elif output.startswith("Script completed"):
        call.failed = None


def patched_files(patch, project):
    paths = re.findall(r"""\*\*\* (?:Update|Add|Delete) File: ([^\s\\"'`]+)""", patch)
    return " ".join(sorted({relative(path, project) for path in paths}))


def relative(path, project):
    prefix = project.rstrip("/") + "/"
    return path[len(prefix) :] if project and path.startswith(prefix) else path


def continue_process(open_processes, arguments, output, blocked):
    session = re.search(r"""session_id["']?\s*:\s*(\d+)""", arguments)
    if session:
        key = ("session", int(session.group(1)))
    else:
        cell = re.search(r"cell_id\D*(\d+)", arguments)
        key = ("cell", int(cell.group(1)) if cell else -1)
    call = open_processes.get(key)
    if call is None:
        return
    call.duration = (call.duration or 0.0) + blocked
    call.long_output = call.long_output or long_output(output)
    if key[0] == "session":
        exit_code = re.search(r'Process exited with code (-?\d+)|"exit_code":\s*(-?\d+)', output)
        if exit_code:
            set_exit(call, int(exit_code.group(1) or exit_code.group(2)), output)
    elif not output.startswith("Script running"):
        finish_script(call, output)


WRAPPERS = {"sudo", "env", "time", "timeout", "nohup", "exec", "command", "xvfb-run", "stdbuf", "nice", "setsid"}
SKIPPED = {
    "while",
    "until",
    "cd",
    "pushd",
    "popd",
    "set",
    "export",
    "source",
    ".",
    "echo",
    "printf",
    "fi",
    "done",
    "esac",
    "true",
    ":",
    "}",
    ")",
    "wait",
    "trap",
    "local",
    "unset",
    "shopt",
    "ulimit",
    "for",
    "case",
    "select",
    "function",
    "else",
}
SUBCOMMAND_TOOLS = {
    "git",
    "npm",
    "pnpm",
    "yarn",
    "npx",
    "bun",
    "docker",
    "cargo",
    "go",
    "mvn",
    "mvnw",
    "gradle",
    "gradlew",
    "kubectl",
    "gh",
    "uv",
    "pip",
    "pip3",
    "apt",
    "apt-get",
    "systemctl",
    "make",
    "dotnet",
    "composer",
    "drush",
    "ddev",
    "poetry",
    "pytest",
    "vagrant",
    "tourikos-job",
    "flutter",
    "dart",
    "rails",
    "bundle",
}
OPTIONS_WITH_VALUE = {
    "-C",
    "-c",
    "--filter",
    "-F",
    "--dir",
    "--prefix",
    "-w",
    "--workspace",
    "-pl",
    "-f",
    "--file",
    "-p",
    "--project-name",
    "--repo",
    "-R",
}
GATE_COMMANDS = {"tourikos-gate", "tourikos-secret", "tourikos-ssh-key"}
GATE_FAMILY = "gate commands"
WAITING = re.compile(
    r"AskUserQuestion|request_user_input|^Agent$|^Task$|wait_agent|t3_thread_wait|t3_background_wait|TaskOutput|ExitPlanMode"
)


def step_names(call: Call):
    if call.tool not in ("Bash", "shell"):
        return []
    return [name_of(words) for words in segments(call.command)]


def family(call: Call):
    if call.tool not in ("Bash", "shell"):
        return call.tool
    if "sleep" in call.steps and re.search(r"\b(?:for|while|until)\b", call.command):
        return "wait loop"
    first = next((step for step in call.steps if step not in QUICK), call.steps[0] if call.steps else "shell: other")
    return GATE_FAMILY if first in GATE_COMMANDS else first


def segments(command: str, variables=None):
    variables = {} if variables is None else variables
    command = re.sub(
        r"(?:^|(?<=[\s;&|(]))(?:/\S*/)?(?:bash|sh)(?:\s+-[\w-]+)*\s*<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n\s*\2\s*(?=\n|$)",
        r"\3",
        command,
        flags=re.S,
    )
    command = re.sub(r"<<-?\s*(['\"]?)(\w+)\1(.*?)\n.*?\n\s*\2\s*(?=\n|$)", r"\3", command, flags=re.S)
    command = re.sub(r"(?<![\w.$-])\d+(?=>)", "", command)
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = command.split()
    groups = [[]]
    redirect_target = False
    word_parens = 0
    for token in tokens:
        if redirect_target:
            redirect_target = False
        elif token and set(token) <= set("<>") or token in (">&", "<&", "&>", "&>>"):
            redirect_target = True
        elif token in ("<(", ">("):
            groups.append([])
        elif token and set(token) <= set(";&|()\n"):
            if "(" in token and groups[-1] and not groups[-1][-1].endswith(("$", "=")):
                word_parens += token.count("(")
                continue
            if word_parens and ")" in token:
                word_parens = max(0, word_parens - token.count(")"))
                if set(token) <= set(")"):
                    continue
            groups.append([])
        else:
            groups[-1].append(token)
    result = []
    for words in groups:
        while words and words[0] in ("do", "then", "else", "elif", "if", "{", "!"):
            words = words[1:]
        while words and (
            (assignment := re.match(r"^(\w+)=(.*)$", words[0]))
            or words[0] in WRAPPERS
            or re.match(r"^-|^\d+(?:\.\d+)?[smh]?$", words[0])
        ):
            if assignment:
                variables[assignment.group(1)] = assignment.group(2)
            words = words[1:]
        if not words or words[0] in SKIPPED or words[0].startswith("#"):
            continue
        reference = re.match(r"^\$\{?(\w+)\}?$", words[0])
        if reference and reference.group(1) in variables:
            words[0] = variables[reference.group(1)]
        words[0] = words[0].strip("'\"`$")
        if not words[0]:
            continue
        program = words[0].rsplit("/", 1)[-1]
        if program in ("bash", "sh") and (
            inline := next((i for i, w in enumerate(words) if re.match(r"^-\w*c$", w)), None)
        ):
            result.extend(segments(words[inline + 1] if inline + 1 < len(words) else "", variables))
            continue
        result.append(words)
    return result


def name_of(words):
    program = words[0].rstrip("/").rsplit("/", 1)[-1] or words[0]
    if program in ("python", "python3") and len(words) > 2 and words[1] == "-m":
        return f"{program} -m {words[2]}"
    if program in SUBCOMMAND_TOOLS:
        arguments = []
        for word in words[1:]:
            if arguments and arguments[-1] in OPTIONS_WITH_VALUE:
                arguments[-1] = "-"
                continue
            arguments.append(word)
        positional = [word for word in arguments if not word.startswith("-") and "=" not in word]
        subcommand = positional[0] if positional else ""
        if program in ("npm", "pnpm", "yarn", "bun") and subcommand == "run" and len(positional) > 1:
            subcommand = positional[1]
        return f"{program} {subcommand}".strip()
    return program


def similar(failed: Call, later: Call):
    if failed.tool != later.tool:
        return False
    if failed.tool in FILE_TOOLS:
        return failed.command == later.command
    if failed.tool not in ("Bash", "shell"):
        return True
    if failed.family != later.family and failed.kind != "harness":
        return False
    return difflib.SequenceMatcher(None, failed.command[:500], later.command[:500]).ratio() >= SIMILARITY


def link_retries(calls: list[Call]):
    by_session = defaultdict(list)
    for call in calls:
        by_session[call.session].append(call)
    for session_calls in by_session.values():
        session_calls.sort(key=lambda call: call.start)
        for index, call in enumerate(session_calls):
            if not call.failed or call.in_chain or call.kind == "not a failure":
                continue
            end = call.start + (call.duration or 0.0)
            previous_end = end
            gap = 0
            for later in session_calls[index + 1 :]:
                if later.start - previous_end > IDLE_LIMIT:
                    break
                if later.start < end + MODEL_TURN:
                    continue
                previous_end = max(previous_end, later.start + (later.duration or 0.0))
                if later.in_chain or not similar(call, later):
                    gap += 1
                    if gap > RETRY_WINDOW:
                        break
                    continue
                gap = 0
                later.in_chain = True
                call.retry_turns += 1
                if later.failed is False or later.kind == "not a failure":
                    end = later.start
                    break
                end = later.start + (later.duration or 0.0)
            call.time_lost = max(0.0, end - call.start)


def collect(harness, since, until):
    seen = set()
    calls = []
    if harness in (None, "claude"):
        for path in sorted(CLAUDE_DIR.rglob("*.jsonl")):
            calls.extend(parse_claude(path, seen))
    if harness in (None, "codex"):
        for path in sorted(CODEX_DIR.rglob("*.jsonl")):
            calls.extend(parse_codex(path))
    if since is not None or until is not None:
        calls = [
            call
            for call in calls
            if call.start > 0 and (since is None or call.start >= since) and (until is None or call.start < until)
        ]
    for call in calls:
        if wrapped := THREAD_WORLD.fullmatch(call.command):
            call.command = wrapped.group(2)
        call.steps = step_names(call)
        call.family = family(call)
        # only the gate's 403 page puts an error on a call that didn't fail: curl exits 0 on it, a file read quotes it
        if call.failed is False and call.error:
            call.failed = any(step not in QUICK for step in call.steps)
            call.error = call.error if call.failed else ""
        if call.failed:
            call.cause, call.kind = classify(call)
            call.subcause = subcause(call)
    link_retries(calls)
    calls.sort(key=lambda call: (call.harness, call.session, call.start, call.tool))
    return calls


def minutes(seconds):
    return f"{seconds / 60:,.1f}"


def table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def report(calls: list[Call]):
    failed = [call for call in calls if call.failed]
    real_failures = [call for call in failed if call.kind != "not a failure"]
    unknown = sum(1 for call in calls if call.failed is None)
    starts = [call.start for call in calls if call.start]
    span = (
        " to ".join(datetime.fromtimestamp(t, timezone.utc).date().isoformat() for t in (min(starts), max(starts)))
        if starts
        else "none"
    )
    harness_counts = Counter(call.harness for call in calls)
    sessions = len({call.session for call in calls})
    sections = [
        "# Transcript miner report",
        f"Calls: {len(calls):,} ({', '.join(f'{h} {n:,}' for h, n in sorted(harness_counts.items()))}) "
        f"in {sessions:,} sessions, {span}. Failed: {len(failed):,} "
        f"({len(real_failures):,} real failures). Outcome unknown: {unknown:,}.",
        "## Time sinks",
        "Every call, grouped by command family, ranked by total time. Waits on a human or another agent are listed apart.",
        time_sink_table([call for call in calls if not WAITING.search(call.tool)]),
        "## Waiting on a human or another agent",
        time_sink_table([call for call in calls if WAITING.search(call.tool)], limit=15),
        "## Failure causes",
        f"Share is of the {len(real_failures):,} real failures. Retry turns and time lost come from retry chains.",
        cause_table(failed, len(real_failures)),
        "## Sub-causes",
        "Each environment cause split by the rules in `causes.py`. Claimed: the module that removes it.",
        subcause_table(failed),
        "## Reruns after long output",
        "Shell calls whose output the harness cut or saved to a file. A work command is one that is not a file read. "
        f"A rerun is one of the next {RERUN_WINDOW} shell calls of the session that runs the same or a similar command "
        "(the retry rule's similarity), unchanged or with an output filter. So the count is an upper bound.",
        long_output_table(calls),
        "## Failure kinds",
        kind_table(failed, len(real_failures)),
        "## Unclassified error lines",
        unclassified_table(failed),
        "## Samples",
        samples(failed),
    ]
    return "\n\n".join(sections) + "\n"


def time_sink_table(calls, limit=40):
    groups = defaultdict(list)
    for call in calls:
        if call.duration is not None:
            groups[call.family].append(call)
    ranked = sorted(groups.items(), key=lambda item: (-sum(c.duration for c in item[1]), item[0]))[:limit]
    rows = []
    for name, group in ranked:
        durations = sorted(c.duration for c in group)
        failures = sum(1 for c in group if c.failed and c.kind != "not a failure")
        rows.append(
            (
                f"`{name}`",
                f"{len(group):,}",
                minutes(sum(durations)),
                f"{statistics.median(durations):.1f}",
                f"{durations[int(len(durations) * 0.9)]:.1f}",
                f"{100 * failures / len(group):.0f}%",
            )
        )
    return table(["Family", "Calls", "Total min", "Median s", "p90 s", "Failed"], rows)


def cause_table(failed, real_total):
    groups = defaultdict(list)
    for call in failed:
        groups[(call.cause, call.kind)].append(call)
    ranked = sorted(groups.items(), key=lambda item: (-sum(c.retry_turns for c in item[1]), -len(item[1]), item[0]))
    rows = []
    for (cause, kind), group in ranked:
        share = f"{100 * len(group) / real_total:.1f}%" if kind != "not a failure" and real_total else "-"
        rows.append(
            (
                cause,
                kind,
                f"{len(group):,}",
                share,
                sum(c.retry_turns for c in group),
                minutes(sum(c.time_lost for c in group)),
            )
        )
    return table(["Cause", "Kind", "Failed calls", "Share", "Retry turns", "Time lost min"], rows)


def subcause_table(failed):
    groups = defaultdict(list)
    for call in failed:
        if call.kind == "environment":
            groups[(call.cause, call.subcause)].append(call)
    rows = []
    for (cause, name), group in sorted(groups.items(), key=lambda item: (item[0][0], -len(item[1]), item[0][1])):
        rows.append(
            (
                cause,
                name,
                claim_of(cause, name),
                f"{len(group):,}",
                len({c.session for c in group}),
                sum(c.retry_turns for c in group),
                minutes(sum(c.time_lost for c in group)),
            )
        )
    return table(["Cause", "Sub-cause", "Claimed by", "Failed calls", "Sessions", "Retry turns", "Time lost min"], rows)


def unfiltered(command):
    return OUTPUT_FILTER.split(command.strip(), maxsplit=1)[0][:500]


def long_output_table(calls):
    by_session = defaultdict(list)
    for call in calls:
        if call.tool in ("Bash", "shell"):
            by_session[(call.harness, call.session)].append(call)
    shell = Counter()
    groups = defaultdict(lambda: {"calls": 0, "work": 0, "reruns": 0, "seconds": 0.0})
    for (harness, _), session_calls in by_session.items():
        session_calls.sort(key=lambda call: call.start)
        shell[harness] += len(session_calls)
        for index, call in enumerate(session_calls):
            if not call.long_output:
                continue
            group = groups[(harness, call.long_output)]
            group["calls"] += 1
            if call.family in QUICK:
                continue
            group["work"] += 1
            command = unfiltered(call.command)
            rerun = next(
                (
                    later
                    for later in session_calls[index + 1 : index + 1 + RERUN_WINDOW]
                    if later.family == call.family
                    and (later.command.strip() == call.command.strip() or OUTPUT_FILTER.search(later.command))
                    and difflib.SequenceMatcher(None, command, unfiltered(later.command)).ratio() >= SIMILARITY
                ),
                None,
            )
            if rerun:
                group["reruns"] += 1
                group["seconds"] += rerun.duration or 0.0
    rows = [
        (
            harness,
            f"{shell[harness]:,}",
            state,
            f"{group['calls']:,}",
            f"{group['work']:,}",
            group["reruns"],
            minutes(group["seconds"]),
        )
        for (harness, state), group in sorted(groups.items())
    ]
    return table(["Harness", "Shell calls", "Output", "Calls", "Work commands", "Rerun", "Rerun min"], rows)


def kind_table(failed, real_total):
    groups = defaultdict(list)
    for call in failed:
        groups[call.kind].append(call)
    rows = []
    for kind, group in sorted(groups.items(), key=lambda item: -len(item[1])):
        share = f"{100 * len(group) / real_total:.1f}%" if kind != "not a failure" and real_total else "-"
        rows.append(
            (
                kind,
                f"{len(group):,}",
                share,
                sum(c.retry_turns for c in group),
                minutes(sum(c.time_lost for c in group)),
            )
        )
    return table(["Kind", "Failed calls", "Share", "Retry turns", "Time lost min"], rows)


def error_line(call: Call):
    lines = [line.strip() for line in call.error.splitlines() if line.strip()]
    lines = [
        line
        for line in lines
        if not re.match(r"^(Exit code|Chunk ID|Wall time|Process exited|Original token|Output:|Script)", line)
    ]
    line = lines[-1] if lines else "(no output)"
    return re.sub(r"\d+", "N", line)[:120]


def unclassified_table(failed, limit=40):
    lines = Counter((call.family, error_line(call)) for call in failed if call.cause == "unclassified")
    rows = [(n, f"`{fam}`", line.replace("|", "\\|")) for (fam, line), n in lines.most_common(limit)]
    return table(["Count", "Family", "Last error line"], rows)


def samples(failed, per_cause=5):
    groups = defaultdict(list)
    for call in failed:
        groups[call.cause].append(call)
    parts = []
    for cause in sorted(groups):
        group = groups[cause]
        step = max(1, len(group) // per_cause)
        parts.append(f"### {cause}")
        for call in group[::step][:per_cause]:
            when = datetime.fromtimestamp(call.start, timezone.utc).isoformat(timespec="seconds")
            snippet = call.error[-300:].replace("```", "'''")
            parts.append(
                f"- {call.harness} `{call.session}` {when} `{call.family}` retry turns {call.retry_turns}\n\n```\n{call.command[:200]}\n---\n{snippet}\n```"
            )
    return "\n\n".join(parts)


def main():
    parser = argparse.ArgumentParser(
        description="Rank where coding agents lose time and which errors cause retry turns."
    )
    parser.add_argument(
        "--since",
        type=instant,
        help="only calls at or after this time, e.g. 2026-06-01 or 2026-10-30T00:00:00+02:00 (no offset means UTC)",
    )
    parser.add_argument("--until", type=instant, help="only calls before this time, same format as --since")
    parser.add_argument("--harness", choices=["claude", "codex"])
    parser.add_argument("--out", type=Path, default=Path(".plans/scratch/miner"))
    args = parser.parse_args()
    calls = collect(args.harness, args.since, args.until)
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "calls.jsonl").open("w") as rows:
        for call in calls:
            rows.write(json.dumps(asdict(call)) + "\n")
    (args.out / "report.md").write_text(report(calls))
    print(f"{len(calls):,} calls -> {args.out}/report.md")


if __name__ == "__main__":
    main()
