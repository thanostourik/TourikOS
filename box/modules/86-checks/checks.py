import collections
import contextlib
import fcntl
import fnmatch
import glob
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import tomllib
import warnings

LIB = "/usr/local/lib/tourikos"
NODE = "/opt/node-24/bin/node"
TARGET_SECONDS = 2.0
ANSWER_SECONDS = 1.85
FAILED_EDIT_SECONDS = 5.0
CHECK_SECONDS = 600
WHOLE_FILE = "the file failed"
SENT_FINDINGS = 20
SENT_CHARS = 8000
SYNTAX_FILES = 20
LOCKFILES = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "package-lock.json": "npm"}
TS_FILES = ("*.ts", "*.tsx")
JS_FILES = ("*.js", "*.jsx")
JSON_WITH_COMMENTS = ("tsconfig*.json", "jsconfig*.json", ".eslintrc.json", ".babelrc.json", ".swcrc", "turbo.json",
                      "deno.json", "wrangler.json", "devcontainer.json", "*.code-workspace")
SYNTAX = {".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".xml": "xml", ".svg": "xml",
          ".xsd": "xml", ".xsl": "xml", ".py": "python", ".sh": "shell", ".bash": "shell", ".js": "script",
          ".jsx": "script", ".mjs": "script", ".cjs": "script", ".ts": "script", ".tsx": "script", ".mts": "script",
          ".cts": "script"}
PROFILE_HEAD = """\
# The TourikOS profile of this repo: `tourikos-profile init` wrote it from the repo's files.
# Correct a command that is wrong or slow. `tourikos-check` runs the checks.
# A command runs in `dir` (default: the repo's root) with node_modules/.bin and .venv/bin on PATH.
# {files} stands for the edited paths, or `.` in a full run. {state} is a folder for cache files.
"""

# flying: per session whose edit PreToolUse announced and PostToolUse has not closed, the time of that PreToolUse
Edit = collections.namedtuple("Edit", "epoch flying session")
Check = collections.namedtuple("Check", "name command dir files kind after_edit")
# test: the finding is one test, by its name
Finding = collections.namedtuple("Finding", "file line rule message detail test", defaults=("", False))
Run = collections.namedtuple("Run", "exit seconds findings")
Result = collections.namedtuple("Result", "check new count old flaky seconds")

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
TSC = re.compile(r"^(?P<file>[^\s(][^(]*)\((?P<line>\d+),(?P<column>\d+)\): (?:error|warning) (?P<rule>TS\d+): "
                 r"(?P<message>.+)$")
TSC_GLOBAL = re.compile(r"^error (?P<rule>TS\d+): (?P<message>.+)$")
MAVEN = re.compile(r"^\[ERROR\] (?P<file>/[^:\[]+):(?:\[(?P<line>\d+),(?P<column>\d+)\])? (?P<message>.+)$")
GNU = re.compile(r"^(?P<file>[^\s:][^:]*):(?P<line>\d+):(?:(?P<column>\d+):)? ?(?P<message>\S.*)$")
STYLISH = re.compile(r"^\s+(?P<line>\d+):(?P<column>\d+)\s+(?:error|warning)\s+(?P<message>.+?)"
                     r"(?:\s{2,}(?P<rule>\S+))?$")
BRACKET_RULE = re.compile(r"^(?P<message>.*\S)\s+\[(?:Error/|Warning/)?(?P<rule>[\w@/.-]+)\]$")
LEADING_RULE = re.compile(r"^(?P<rule>[A-Z]+\d+)\s+(?P<message>.+)$")
FAIL = re.compile(r"^\s*FAIL\s+(?P<file>\S+)(?:\s+>\s+(?P<name>.+?))?(?:\s+\[.*\])?$")
JEST = re.compile(r"^\s+● (?P<name>.+)$")
NODE_SPEC = re.compile(r"^\s*✖ (?P<name>.+?)(?: \([\d.]+ms\))?$")
NODE_AT = re.compile(r"^\s*test at (?P<file>.+?):\d+:\d+$")
TAP = re.compile(r"^\s*not ok \d+ - (?P<name>.+?)(?: # .*)?$")
TAP_AT = re.compile(r"^\s*location: '(?P<file>.+):\d+:\d+'$")
PYTEST = re.compile(r"^(?:FAILED|ERROR) (?P<file>[^\s:]+)(?:::(?P<name>\S+))?(?: - .*)?$")
SUREFIRE = re.compile(r"^(?:\[ERROR\]\s+)?(?P<name>[\w$.]+(?:\[[^\]]*\])?(?:\([\w$.]+\))?)\s+(?:--\s+)?"
                      r"Time elapsed: \S+ s(?:ec)?\s+<<< (?:FAILURE|ERROR)!")


class ProfileError(Exception):
    pass


class UnreadableInput(ProfileError):
    def __init__(self, what):
        super().__init__(f"detection wrote no profile yet, because it can't read {what}")


class Worktree:
    def __init__(self, top, git_dir, common):
        self.top = top
        self.state = os.path.join(git_dir, "tourikos", "check")
        self.profile = os.path.join(common, "tourikos", "profile.toml")
        self.flaky = os.path.join(common, "tourikos", "flaky")
        self.seconds = os.path.join(common, "tourikos", "seconds")

    def path(self, name):
        return os.path.join(self.state, name)

    def git(self, *arguments):
        return subprocess.run(["git", "-C", self.top, *arguments], capture_output=True, text=True, check=True).stdout


def worktree_of(folder):
    while folder != "/" and not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    found = subprocess.run(["git", "-C", folder, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir",
                            "--git-common-dir"], capture_output=True, text=True)
    return None if found.returncode else Worktree(*found.stdout.splitlines())


# Staged under a dot name that `tell` reads as neither a note nor a busy marker
def write(path, text):
    staged = os.path.join(os.path.dirname(path), f".{os.getpid()}.{os.path.basename(path)}")
    with open(staged, "w", encoding="utf-8") as file:
        file.write(text)
    os.replace(staged, path)


def read(path, default=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            return file.read()
    except FileNotFoundError:
        return default


def read_json(path):
    return json.loads(read(path, "{}"))


def ensure_state(tree):
    os.makedirs(tree.state, exist_ok=True)
    if not os.path.exists(tree.path("id")):
        write(tree.path("id"), os.urandom(4).hex() + "\n")


@contextlib.contextmanager
def locked(tree):
    with open(tree.path("lock"), "a") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def count(number, noun):
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def load_profile(tree):
    with open(tree.profile, "rb") as file:
        profile = tomllib.load(file)
    checks = []
    for name, entry in profile.get("checks", {}).items():
        kind = entry.get("kind", "")
        check = Check(name, entry["command"], entry.get("dir", "."), entry.get("files", []), kind,
                      entry.get("after_edit", kind != "test"))
        if not (isinstance(check.files, list) and isinstance(check.after_edit, bool)
                and all(isinstance(value, str) for value in (check.command, check.dir, kind, *check.files))):
            raise TypeError(f"checks.{name}: command, dir, and kind are strings, files is a list of strings, "
                            "and after_edit is true or false")
        checks.append(check._replace(files=tuple(check.files)))
    return checks


def profile_checks(tree):
    if not os.path.exists(tree.profile):
        os.makedirs(os.path.dirname(tree.profile), exist_ok=True)
        write(tree.profile, detect(tree))
    try:
        return load_profile(tree)
    except (tomllib.TOMLDecodeError, KeyError, AttributeError, TypeError) as error:
        raise ProfileError(f"{tree.profile} is not a profile: {error!r}") from None


def matches(check, path):
    return not check.files or any(fnmatch.fnmatchcase(path, pattern) for pattern in check.files)


def toml_key(name):
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)


def toml_string(value):
    return json.dumps(value, ensure_ascii=False)


def profile_text(checks, runs):
    lines = [PROFILE_HEAD, "[install]", "commands = []"]
    for check in checks:
        lines += ["", f"[checks.{toml_key(check.name)}]", f"command = {toml_string(check.command)}"]
        if check.dir != ".":
            lines.append(f"dir = {toml_string(check.dir)}")
        if check.files:
            lines.append(f"files = [{', '.join(map(toml_string, check.files))}]")
        if check.kind:
            lines.append(f"kind = {toml_string(check.kind)}")
        if check.after_edit != (check.kind != "test"):
            lines.append(f"after_edit = {'true' if check.after_edit else 'false'}")
    for name, (command, ready) in runs.items():
        lines += ["", f"[run.{toml_key(name)}]", f"command = {toml_string(command)}", f"ready = {toml_string(ready)}"]
    text = "\n".join(lines) + "\n"
    tomllib.loads(text)
    return text


def package_json(tree, folder):
    try:
        with open(os.path.join(tree.top, folder, "package.json"), encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def dependencies(data):
    return {**data.get("dependencies", {}), **data.get("devDependencies", {})}


def workspace_folders(tree, tracked):
    patterns = package_json(tree, ".").get("workspaces", [])
    if isinstance(patterns, dict):
        patterns = patterns.get("packages", [])
    if "pnpm-workspace.yaml" in tracked:
        import yaml
        # an edit may have just deleted the file, or broken it: a profile written now would lack the packages for good
        try:
            with open(os.path.join(tree.top, "pnpm-workspace.yaml"), encoding="utf-8") as file:
                patterns = patterns + ((yaml.safe_load(file) or {}).get("packages") or [])
        except FileNotFoundError:
            pass
        except (yaml.YAMLError, AttributeError, TypeError) as error:
            raise UnreadableInput(f"pnpm-workspace.yaml: {' '.join(str(error).split())}") from None
    folders = {os.path.dirname(path) for path in tracked if os.path.basename(path) == "package.json"}
    return sorted(folder for folder in folders if any(in_workspace(folder, pattern) for pattern in patterns))


# a workspace pattern's * stays inside one folder name, unlike a check's files pattern
def in_workspace(folder, pattern):
    pattern = pattern.removeprefix("./").rstrip("/")
    if "**" in pattern:
        return fnmatch.fnmatchcase(folder, pattern)
    parts, wanted = folder.split("/"), pattern.split("/")
    return len(parts) == len(wanted) and all(map(fnmatch.fnmatchcase, parts, wanted))


def node_prefix(tree, folder):
    program = f"{LIB}/worktree-ready"
    if not os.access(program, os.X_OK):
        return ""
    pinned = subprocess.run([program, "--node", folder], cwd=tree.top, capture_output=True, text=True).stdout.strip()
    first = subprocess.run(["bash", "-c", "command -v node"], capture_output=True, text=True).stdout.strip()
    return f"PATH={pinned}:$PATH " if pinned and not os.path.samefile(f"{pinned}/node", first or pinned) else ""


def in_folder(folder, patterns):
    return tuple(pattern if folder == "." else f"{folder}/{pattern}" for pattern in patterns)


def manager_of(folder, tracked):
    while True:
        for lockfile, manager in LOCKFILES.items():
            if os.path.normpath(os.path.join(folder, lockfile)) in tracked:
                return manager
        if folder in (".", ""):
            return "npm"
        folder = os.path.dirname(folder) or "."


def dev_server(script):
    words = script.split()
    port = next((words[index + 1] for index, word in enumerate(words[:-1]) if word in ("-p", "--port")), None)
    port = next((word.split("=", 1)[1] for word in words if word.startswith("--port=")), port)
    if words[:2] == ["next", "dev"]:
        return port or "3000"
    if words[:1] == ["vite"] and (len(words) == 1 or words[1] in ("dev", "serve") or words[1].startswith("-")):
        return port or "5173"
    return None


def detect(tree):
    tracked = set(tree.git("ls-files", "-z").split("\0")) - {""}
    workspace = workspace_folders(tree, tracked)
    folders = [folder for folder in sorted({os.path.dirname(path) or "." for path in tracked
                                            if os.path.basename(path) in LOCKFILES} | {"."} | set(workspace))
               if os.path.join(folder, "package.json").removeprefix("./") in tracked]
    names = {package_json(tree, folder).get("name"): folder for folder in workspace}
    root_dependencies = dependencies(package_json(tree, "."))
    found, runs = [], {}

    def add(name, folder, command, files, kind="", after_edit=None):
        label = name if folder == "." else f"{name}-{os.path.basename(folder)}"
        while any(check.name == label for check in found):
            label += "-2"
        found.append(Check(label, command.replace("{name}", label), folder, files, kind,
                           kind != "test" if after_edit is None else after_edit))

    def used_folders(folder, seen):
        for name in dependencies(package_json(tree, folder)):
            if name in names and names[name] not in seen:
                seen.append(names[name])
                used_folders(names[name], seen)
        return seen

    for folder in folders:
        data = package_json(tree, folder)
        scripts = data.get("scripts", {})
        prefix = node_prefix(tree, folder)
        manager = manager_of(folder, tracked)
        sources = TS_FILES
        config = read(os.path.join(tree.top, folder, "tsconfig.json"), "")
        if re.search(r'"allowJs"\s*:\s*true', config):
            sources += JS_FILES
        covered = sum((in_folder(used, sources) for used in used_folders(folder, [folder])), ())
        script = next((scripts[name] for name in ("typecheck", "type-check", "check-types", "tsc")
                       if re.fullmatch(r"tsc( [^&|;<>]*)?", scripts.get(name, ""))), None)
        if script is None and config and "typescript" in {**root_dependencies, **dependencies(data)}:
            script = "tsc --noEmit"
        if script and re.search(r" (-b|--build)\b", script):
            add("typecheck", folder, f"{prefix}{script} --pretty false", covered)
        elif script:
            add("typecheck", folder, f"{prefix}tourikos-{script} --incremental --tsBuildInfoFile "
                "{state}/{name}.tsbuildinfo --pretty false", covered)
        if re.fullmatch(r"(eslint|next lint)( \.)?", scripts.get("lint", "")):
            add("lint", folder, f"{prefix}eslint {{files}}", in_folder(folder, TS_FILES + JS_FILES), after_edit=False)
        test = scripts.get("test", "")
        if test and "no test specified" not in test and not (folder == "." and workspace):
            add("test", folder, f"{prefix}{manager} test", (), "test")
        port = dev_server(scripts.get("dev", ""))
        if port:
            command = f"{prefix}{manager} run dev"
            if folder != ".":
                command = f"cd {shlex.quote(folder)} && {command}"
            runs["web" if "web" not in runs else f"web-{os.path.basename(folder)}"] = (command, f"port {port}")

    if not any(check.kind == "test" for check in found):
        node_tests = sorted({f"{path.split('/')[0]}/**/*.test.{path.rsplit('.', 1)[1]}" for path in tracked
                             if "/" in path and re.search(r"\.test\.[cm]?[jt]s$", path)
                             and "node:test" in read(os.path.join(tree.top, path), "")})
        if node_tests:
            add("test", ".", f"{node_prefix(tree, '.')}node --test {shlex.join(node_tests)}", (), "test")

    for pom in sorted(path for path in tracked if os.path.basename(path) == "pom.xml" and path.count("/") <= 1):
        folder = os.path.dirname(pom) or "."
        maven = "./mvnw" if os.path.join(folder, "mvnw").removeprefix("./") in tracked else "mvn"
        compiler = "mvnd" if maven == "mvn" and shutil.which("mvnd") else maven
        add("compile", folder, f"{compiler} -B -q compile", in_folder(folder, ("*.java", "pom.xml")))
        if any(path.startswith(os.path.join(folder, "src/test/").removeprefix("./")) for path in tracked):
            add("test", folder, f"{maven} -B -q test", (), "test")

    if "pyproject.toml" in tracked:
        try:
            with open(os.path.join(tree.top, "pyproject.toml"), "rb") as file:
                tools = tomllib.load(file).get("tool", {})
        except FileNotFoundError:
            tools = {}
        except tomllib.TOMLDecodeError as error:
            raise UnreadableInput(f"pyproject.toml: {error}") from None
        if "ruff" in tools:
            add("lint", ".", "ruff check --output-format concise {files}", ("*.py",))
        if "mypy" in tools:
            add("typecheck", ".", "mypy .", ("*.py",))
        if "pytest" in tools or any(re.search(r"(^|/)test_[^/]*\.py$", path) for path in tracked):
            add("test", ".", "pytest -q", (), "test")
    return profile_text(found, runs)


def identity(finding):
    return "\t".join((finding.file, finding.rule, finding.message))


def tail(text, lines=5):
    kept = [line for line in text.splitlines() if line.strip()][-lines:]
    return "\n".join(line[:300] for line in kept)


def read_errors(text, tree, folder):
    found, stylish_file = [], ""

    def inside(file):
        path = os.path.normpath(os.path.join(folder, file))
        relative = os.path.relpath(path, tree.top)
        return relative if os.path.exists(path) and not relative.startswith("..") else None

    for line in text.splitlines():
        match = TSC.match(line) or MAVEN.match(line)
        if match:
            file = inside(match["file"])
            if file:
                rule = match.groupdict().get("rule") or ""
                where = f"{match['line']}:{match['column']}" if match["line"] else ""
                finding = Finding(file, where, rule, match["message"])
                # Maven prints each compiler error twice: in its list, and again under "Compilation failure"
                if finding not in found:
                    found.append(finding)
            continue
        match = TSC_GLOBAL.match(line)
        if match:
            found.append(Finding("", "", match["rule"], match["message"]))
            continue
        match = STYLISH.match(line)
        if match and stylish_file:
            where = f"{match['line']}:{match['column']}"
            found.append(Finding(stylish_file, where, match["rule"] or "", match["message"]))
            continue
        match = GNU.match(line)
        file = match and inside(match["file"])
        if file:
            message = re.sub(r"^(error|warning): ", "", match["message"])
            ruled = BRACKET_RULE.match(message) or LEADING_RULE.match(message)
            if message.startswith("note: ") and not ruled:
                continue
            where = match["line"] + (f":{match['column']}" if match["column"] else "")
            found.append(Finding(file, where, ruled["rule"] if ruled else "", ruled["message"] if ruled else message))
            continue
        stylish_file = (line.strip() == line and line and inside(line)) or ""
    return found


def read_tests(text, tree, folder):
    found, whole_files, test_file, at, tap = {}, {}, "", "", None

    def inside(file):
        path = os.path.normpath(os.path.join(folder, file))
        relative = os.path.relpath(path, tree.top)
        return file if relative.startswith("..") else relative

    # without a name, the whole file failed
    def add(file, name):
        finding = Finding(file, "", "", name or WHOLE_FILE, test=bool(name))
        found.setdefault(identity(finding), finding)

    # node lists a test file that failed to load under the file's own path
    def node_name(file, name):
        return "" if file and inside(name) == file else name

    lines = text.splitlines()
    if any(line.strip() == "✖ failing tests:" for line in lines):
        lines = lines[max(index for index, line in enumerate(lines) if line.strip() == "✖ failing tests:") + 1:]
    for line in lines:
        match = FAIL.match(line)
        if match:
            test_file = inside(match["file"])
            if match["name"]:
                add(test_file, match["name"])
            else:
                whole_files[test_file] = len(found)
            continue
        match = JEST.match(line)
        if match and test_file and match["name"] != "Console":
            add(test_file, match["name"])
            continue
        match = NODE_AT.match(line)
        if match:
            at = inside(match["file"].removeprefix("file://"))
            continue
        match = NODE_SPEC.match(line)
        if match:
            add(at, node_name(at, match["name"]))
            at = ""
            continue
        match = TAP.match(line)
        if match:
            if tap is not None:
                add("", tap)
            tap = match["name"]
            continue
        match = TAP_AT.match(line)
        if match and tap is not None:
            add(inside(match["file"]), node_name(inside(match["file"]), tap))
            tap = None
            continue
        match = PYTEST.match(line)
        if match:
            add(inside(match["file"]), match["name"])
            continue
        match = SUREFIRE.match(line)
        if match:
            add("", match["name"])
    if tap is not None:
        add("", tap)
    for file in whole_files:
        if not any(finding.file == file for finding in found.values()):
            add(file, "")
    return list(found.values())


def file_name(check):
    return re.sub(r"[^\w.-]", lambda match: f"%{ord(match[0]):06x}", check.name)


def run_check(tree, check, files, stale):
    folder = os.path.join(tree.top, check.dir)
    listed = "."
    if files is not None:
        inside = [os.path.relpath(os.path.join(tree.top, path), folder) for path in files
                  if matches(check, path) and os.path.exists(os.path.join(tree.top, path))]
        if not inside and "{files}" in check.command:
            return Run(0, 0.0, [])
        listed = " ".join(map(shlex.quote, inside))
    command = check.command.replace("{files}", listed).replace("{state}", shlex.quote(tree.state))
    tools, parent = [], folder
    while True:
        tools += [path for path in (f"{parent}/node_modules/.bin", f"{parent}/.venv/bin") if os.path.isdir(path)]
        if parent == tree.top or not parent.startswith(tree.top):
            break
        parent = os.path.dirname(parent)
    environment = dict(os.environ, CI="1", PATH=":".join(tools + [os.environ.get("PATH", os.defpath)]))
    output = tree.path(file_name(check) + ".out")
    # one run of a check at a time: the runner, the baseline, and `tourikos-check` share its output file
    with open(f"{output}.lock", "a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if stale():
                    return None
                time.sleep(0.02)
        started = time.monotonic()
        try:
            with open(output, "wb") as file:
                process = subprocess.Popen(["bash", "-c", command], cwd=folder, env=environment,
                                           stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT,
                                           start_new_session=True)
        except FileNotFoundError:
            return Run(127, 0.0, [Finding("", "", "", f"the folder {check.dir} is missing")])
        timed_out = False
        try:
            while process.poll() is None and not timed_out:
                timed_out = time.monotonic() - started > CHECK_SECONDS
                if stale():
                    return None
                time.sleep(0.02)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        seconds = time.monotonic() - started
        text = ANSI.sub("", read(output, ""))
    if timed_out:
        return Run(124, seconds, [Finding("", "", "", f"timed out after {CHECK_SECONDS} s", tail(text))])
    tests = read_tests(text, tree, folder) if check.kind == "test" else []
    findings = tests or read_errors(text, tree, folder)
    if process.returncode and not findings:
        findings = [Finding("", "", "", f"exit {process.returncode}, and no error line was recognized",
                            f"{tail(text)}\nfull output: {output}")]
    return Run(process.returncode, seconds, findings)


def changed_files(tree):
    status = tree.git("--no-optional-locks", "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    return {entry[3:] for entry in status.split("\0") if entry}


# A baseline taken after edits can't tell what they broke in other files. It saves what it found there, and
# the next pass or `tourikos-check` tells it once, in a text that no later edit withdraws.
def save_late(tree, check, findings):
    lines = [f"{check.name} first ran after your edits, so it can't tell what they broke in other files. "
             f"It found {count(len(findings), noun_of(check))} there, now counted as there before you started:"]
    lines += [f"  {shown(finding)}" for finding in findings]
    full = tree.path(file_name(check) + ".late")
    write(full, "\n".join(lines) + "\n")
    sent = SENT_FINDINGS + 1
    while True:
        more = [f"  and {len(lines) - sent} more: {full} lists them all"] if sent < len(lines) else []
        text = "\n".join(lines[:sent] + more)
        if len(text) <= SENT_CHARS or sent == 1:
            break
        sent -= 1
    write(tree.path(file_name(check) + ".untold"), text)


def tell_late(tree, session):
    with locked(tree):
        for untold in sorted(glob.glob(glob.escape(tree.state) + "/*.untold")):
            name = os.path.basename(untold).removesuffix(".untold")
            if session is None:
                print(read(tree.path(name + ".late")), end="")
            else:
                publish(tree, session, f"late-{note_name(tree)}-{name}", read(untold))
            os.unlink(untold)


def baseline_of(tree, check, run):
    changed = changed_files(tree)
    kept = [finding for finding in run.findings if finding.file not in changed]
    entry = {"command": check.command, "taken": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "exit": run.exit,
             "seconds": round(run.seconds, 2), "findings": collections.Counter(map(identity, kept))}
    with locked(tree):
        # saved before the baseline is stored: a runner that is killed in between saves it again
        if changed and kept:
            save_late(tree, check, kept)
        baseline = read_json(tree.path("baseline.json"))
        baseline[check.name] = entry
        write(tree.path("baseline.json"), json.dumps(baseline, indent=1) + "\n")
    return entry


def flaky_tests(tree):
    return set(read(tree.flaky, "").splitlines())


# The new findings, how many they are, and how many findings are old
def compare(findings, before):
    groups = collections.OrderedDict()
    for finding in findings:
        groups.setdefault(identity(finding), []).append(finding)
    new, extra, old = [], 0, 0
    for key, group in groups.items():
        known = before.get(key, 0)
        if known == 0:
            new += group
        elif len(group) > known:
            lines = ",".join(finding.line for finding in group if finding.line)
            new.append(group[0]._replace(line=lines, detail=f"{len(group)} now, {known} before you started"))
        extra += max(len(group) - known, 0)
        old += min(len(group), known)
    return new, extra, old


# The new failures that are flaky: the known ones, and those that pass in a second run. None when the run went stale.
def flaky_among(tree, check, run, new, files, stale):
    # only a test with a name can be flaky: a whole file or an exit code would cover every later failure
    tests = [finding for finding in new if finding.test]
    known = flaky_tests(tree) if tests else set()
    flaky = [finding for finding in tests if f"{check.name}\t{identity(finding)}" in known]
    suspects = [finding for finding in tests if finding not in flaky]
    if not suspects:
        return flaky
    again = run_check(tree, check, files, stale)
    if again is None:
        return None
    failing = {identity(finding) for finding in again.findings}
    # a rerun that fails without any of the first run's failures didn't get as far as the tests
    if again.exit and not failing & {identity(finding) for finding in run.findings}:
        return flaky
    passed = [finding for finding in suspects if identity(finding) not in failing]
    if passed:
        os.makedirs(os.path.dirname(tree.flaky), exist_ok=True)
        with open(tree.flaky, "a", encoding="utf-8") as file:
            file.writelines(f"{check.name}\t{identity(finding)}\n" for finding in passed)
    return flaky + passed


def evaluate(tree, check, files=None, stale=lambda: False):
    entry = read_json(tree.path("baseline.json")).get(check.name)
    if not entry or entry["command"] != check.command:
        entry = files = None
    run = run_check(tree, check, files, stale)
    if run is None:
        return None
    # a check that timed out, couldn't start, or was killed by a signal says nothing about the code:
    # it is new every time, and never baseline
    if run.exit < 0 or run.exit > 128 or run.exit in (124, 126, 127):
        return Result(check, run.findings, len(run.findings), 0, [], run.seconds)
    if entry is None:
        entry = baseline_of(tree, check, run)
    new, extra, old = compare(run.findings, entry["findings"])
    flaky = flaky_among(tree, check, run, new, files, stale)
    if flaky is None:
        return None
    return Result(check, [finding for finding in new if finding not in flaky], extra - len(flaky), old, flaky,
                  run.seconds)


def shown(finding):
    where = ":".join(part for part in (finding.file, finding.line) if part)
    text = ": ".join(part for part in (where, finding.rule, finding.message) if part)
    if finding.detail:
        text += " (" + finding.detail + ")" if "\n" not in finding.detail else "\n" + finding.detail
    return text[:600].replace("\n", "\n    ")


def noun_of(check):
    return "failing test" if check.kind == "test" else "error"


def new_lines(result, limit):
    lines = [f"{count(result.count, 'new ' + noun_of(result.check))} in {result.check.name}:"]
    lines += [f"  {shown(finding)}" for finding in result.new[:limit]]
    if len(result.new) > limit:
        lines.append(f"  and {len(result.new) - limit} more: `tourikos-check {result.check.name}` lists them")
    return lines


def read_edit(tree):
    try:
        fields = read(tree.path("edit"), "").split()
        flying = {name: float(at) for name, at in (entry.split("@") for entry in fields[1].split(",") if entry != "-")}
        return Edit(int(fields[0]), flying, fields[2])
    except (ValueError, IndexError):
        return None


def note_folder(session):
    return f"/run/user/{os.getuid()}/tourikos/notes/{session}"


def note_name(tree):
    return "check-" + read(tree.path("id")).strip()


def publish(tree, session, name, text):
    os.makedirs(note_folder(session), mode=0o700, exist_ok=True)
    write(os.path.join(note_folder(session), name), text + "\n")


def notes_everywhere(tree, prefix=""):
    return glob.glob(f"/run/user/{os.getuid()}/tourikos/notes/*/{prefix}{note_name(tree)}")


def restore_held_notes(tree):
    for held in notes_everywhere(tree, ".held-"):
        os.replace(held, os.path.join(os.path.dirname(held), note_name(tree)))


def write_edit(tree, epoch, flying, session):
    sessions = ",".join(f"{name}@{at}" for name, at in flying.items()) or "-"
    write(tree.path("edit"), f"{epoch} {sessions} {session}\n")


# An edit of files the checks cover makes every older result stale, and its session gets the next result.
# An edit that failed or that touched other files changes nothing: once no other session has an edit in
# flight, a result that PreToolUse held back is delivered after all.
def record_edit(tree, session, files):
    with locked(tree):
        before = read_edit(tree)
        mine = before and session in before.flying
        others = {name: at for name, at in before.flying.items()
                  if name != session and time.time() - at < FAILED_EDIT_SECONDS} if before else {}
        if files:
            for note in notes_everywhere(tree) + notes_everywhere(tree, ".held-"):
                os.unlink(note)
        elif not mine:
            return None
        else:
            session = before.session
            if not others:
                restore_held_notes(tree)
        epoch = (before.epoch if before else 0) + 1
        write_edit(tree, epoch, others, session)
        with open(tree.path("pending"), "a", encoding="utf-8") as file:
            file.writelines(path + "\n" for path in files)
    return epoch


def start_runner(tree):
    with open(tree.path("runner.log"), "a") as log:
        subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "run", tree.top], stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True)


def after_edit_text(results, before):
    lines, room = [], SENT_FINDINGS
    for result in results:
        if result.new:
            lines += new_lines(result, room)
            room = max(room - len(result.new), 0)
        elif before.get(result.check.name, {}).get("new"):
            lines.append(f"{result.check.name}: clean again")
    return "\n".join(["Checks after your last edit (tourikos-check):"] + lines)[:SENT_CHARS] if lines else ""


# The checks that an edit of these files runs, each with the files it gets: None is a full run
def checks_of_pass(tree, files, last):
    for check in profile_checks(tree):
        before = last.get(check.name, {})
        # a check with new findings runs at every edit: this edit withdrew the note that held them
        if check.after_edit and (before.get("new") or any(matches(check, path) for path in files)):
            again = before.get("files", [])
            # a command with {files} sees only the files it is given: those with new findings go along,
            # and a new finding that names no file needs a full run
            given = None if again is None else [path for path in sorted(files | set(again)) if matches(check, path)]
            yield check, given or None


def run_pass(tree, edit, files):
    def stale():
        now = read_edit(tree)
        return now is None or now.epoch != edit.epoch

    if edit.flying:
        # no PostToolUse follows a failed edit in Codex: after this wait the worktree counts as unchanged
        while time.time() - max(edit.flying.values()) < FAILED_EDIT_SECONDS:
            if stale():
                return False
            time.sleep(0.02)
        with locked(tree):
            if stale():
                return False
            restore_held_notes(tree)
            write_edit(tree, edit.epoch, {}, edit.session)
    started = time.monotonic()
    last = read_json(tree.path("last.json"))
    results = []
    for check, given in checks_of_pass(tree, files, last.get("checks", {})):
        result = evaluate(tree, check, given, stale)
        if result is None:
            return False
        results.append(result)
    with locked(tree):
        if stale():
            return False
        text = after_edit_text(results, last.get("checks", {}))
        if text:
            publish(tree, edit.session, note_name(tree), text)
        outcome = {result.check.name: {"new": len(result.new),
                                       "files": None if any(not finding.file for finding in result.new)
                                       else sorted({finding.file for finding in result.new})}
                   for result in results}
        checks = {**last.get("checks", {}), **outcome}
        seconds = time.monotonic() - started if results else last.get("seconds", 0)
        ended = {"epoch": edit.epoch, "seconds": round(seconds, 2), "checks": checks}
        write(tree.path("last.json"), json.dumps(ended) + "\n")
        os.makedirs(tree.seconds, exist_ok=True)
        for result in results:
            if result.seconds:
                write(os.path.join(tree.seconds, file_name(result.check)), f"{result.seconds:.2f}\n")
    return True


def run(top, baseline):
    tree = worktree_of(top)
    ensure_state(tree)
    runner = open(tree.path("runner.lock"), "a")
    try:
        fcntl.flock(runner, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    done = read_json(tree.path("last.json")).get("epoch")
    if baseline:
        start = read_edit(tree)
        for check in profile_checks(tree):
            if evaluate(tree, check, None, lambda: read_edit(tree) != start) is None:
                break
    while True:
        with locked(tree):
            edit = read_edit(tree)
            if edit is None or edit.epoch == done:
                fcntl.flock(runner, fcntl.LOCK_UN)
                return
            # the paths stay in the file until their pass is recorded: a killed runner leaves them to the next one
            paths = read(tree.path("pending"), "")
        marker = os.path.join(note_folder(edit.session), f".busy-{note_name(tree)}")
        os.makedirs(os.path.dirname(marker), mode=0o700, exist_ok=True)
        staged = os.path.join(os.path.dirname(marker), f".{os.getpid()}.{note_name(tree)}")
        with open(staged, "w") as busy:
            fcntl.flock(busy, fcntl.LOCK_EX)
            os.replace(staged, marker)
            write(tree.path("taken"), f"{edit.epoch}\n")
            try:
                if run_pass(tree, edit, set(paths.splitlines())):
                    with locked(tree):
                        write(tree.path("pending"), read(tree.path("pending"), "")[len(paths):])
                    done = edit.epoch
                tell_late(tree, edit.session)
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(marker)
                    os.rmdir(os.path.dirname(marker))


def syntax_error(path, scripts):
    name = os.path.basename(path)
    kind = SYNTAX.get(os.path.splitext(name)[1].lower())
    if kind == "script":
        if os.path.isfile(path):
            scripts.append(path)
        return None
    if kind is None and "." in name:
        return None
    if kind == "json" and (any(fnmatch.fnmatchcase(name, pattern) for pattern in JSON_WITH_COMMENTS)
                           or {".vscode", ".devcontainer"} & set(path.split("/"))):
        return None
    try:
        with open(path, "rb") as file:
            source = file.read()
    except OSError:
        return None
    if kind is None and source.startswith(b"#!"):
        first = source.split(b"\n", 1)[0].decode(errors="replace")
        shebangs = (("bash", "shell"), ("/sh", "shell"), (" sh", "shell"), ("python", "python"), ("node", "script"))
        kind = next((kind for word, kind in shebangs if word in first), None)
    try:
        if kind == "json":
            json.loads(source)
        elif kind == "yaml":
            import yaml
            for _ in yaml.parse(source, Loader=yaml.CSafeLoader):
                pass
        elif kind == "toml":
            tomllib.loads(source.decode())
        elif kind == "xml":
            from xml.parsers import expat
            expat.ParserCreate().Parse(source, True)
        elif kind == "python":
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                compile(source, path, "exec", dont_inherit=True)
        elif kind == "shell":
            first = source.split(b"\n", 1)[0]
            shell = "sh" if first.startswith(b"#!") and b"bash" not in first else "bash"
            if first.startswith(b"#!") and not re.search(rb"\b(ba|da)?sh\b", first):
                return None
            checked = subprocess.run([shell, "-n", path], capture_output=True, text=True)
            if checked.returncode:
                return checked.stderr.strip().replace(f"{path}: ", "")
        elif kind == "script":
            scripts.append(path)
    except SyntaxError as error:
        return f"line {error.lineno}: {error.msg}"
    except (ValueError, UnicodeDecodeError) as error:
        return str(error)
    except Exception as error:
        if type(error).__module__.split(".")[0] not in ("yaml", "xml", "pyexpat"):
            raise
        return " ".join(str(error).split())
    return None


def syntax_errors(paths):
    scripts = []
    errors = {path: syntax_error(path, scripts) for path in paths}
    if scripts:
        cache = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "tourikos",
                             "node-compile-cache")
        checked = subprocess.run([NODE, f"{LIB}/syntax.js", *scripts], capture_output=True, text=True,
                                 env=dict(os.environ, NODE_COMPILE_CACHE=cache))
        if checked.stdout:
            errors.update(json.loads(checked.stdout))
    return [f"Syntax error in {path}: {error}" for path, error in errors.items() if error]


def edited_paths(harness, data):
    tool_input, response = data.get("tool_input", {}), data.get("tool_response")
    if harness == "codex":
        names = re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$",
                           tool_input.get("command", ""), re.MULTILINE)
        return [os.path.normpath(os.path.join(data.get("cwd", "."), name.strip())) for name in names], False
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    return ([path] if path else []), isinstance(response, str) and response.startswith("Error")


def stat_of(tree, path):
    try:
        found = os.lstat(os.path.join(tree.top, path))
    except OSError:
        return None
    return [found.st_mtime_ns, found.st_size]


# What a shell command changed is what differs from the worktree the hook saw last. A file that git calls
# changed only now counts when it was written since then: a reset makes files differ from HEAD and writes
# none. A file that no longer differs was reverted, unless HEAD moved: a commit changes no file.
def shell_edits(tree):
    ensure_state(tree)
    taken = time.time_ns()
    head = subprocess.run(["git", "-C", tree.top, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    now = {"taken": taken, "head": head, "files": {path: stat_of(tree, path) for path in changed_files(tree)}}
    with locked(tree):
        before = read_json(tree.path("seen.json"))
        write(tree.path("seen.json"), json.dumps(now) + "\n")
    if not before:
        return []
    old, new = before["files"], now["files"]
    edited = {path for path, stat in new.items()
              if (stat != old[path] if path in old else stat is None or stat[0] > before["taken"])}
    if head == before["head"]:
        edited |= old.keys() - new.keys()
    return [os.path.join(tree.top, path) for path in sorted(edited)]


# The next shell command must not take a file that an edit tool wrote for its own change
def mark_seen(tree, files):
    with locked(tree):
        # A shell revert can now match the fingerprint from before the edit.
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tree.path("seen"))
        seen = read_json(tree.path("seen.json"))
        if seen:
            seen["files"].update((path, stat_of(tree, path)) for path in files)
            write(tree.path("seen.json"), json.dumps(seen) + "\n")


def wait_for_result(tree, session, epoch, deadline):
    note = os.path.join(note_folder(session), note_name(tree))
    taken = os.path.join(note_folder(session), f".taken-{os.getpid()}")
    ended = False
    while True:
        # under the lock that edits are recorded and results published with: a note here is this edit's
        with locked(tree):
            now = read_edit(tree)
            if now is None or now.epoch != epoch:
                return ""
            claimed = True
            try:
                os.rename(note, taken)
            except FileNotFoundError:
                claimed = False
        if not claimed:
            if ended or time.monotonic() > deadline:
                return ""
            # the runner publishes before it writes last.json, so one more look finds a result of this edit
            ended = read_json(tree.path("last.json")).get("epoch") == epoch
            if not ended:
                time.sleep(0.01)
            continue
        text = read(taken, "").strip()
        os.unlink(taken)
        with contextlib.suppress(OSError):
            os.rmdir(note_folder(session))
        return text


def edit(harness):
    started = time.monotonic()
    data = json.load(sys.stdin)
    by_shell = data.get("tool_name") == "Bash"
    if by_shell:
        tree = worktree_of(data["cwd"])
        paths, failed = shell_edits(tree) if tree else [], False
    else:
        paths, failed = edited_paths(harness, data)
        tree = worktree_of(os.path.dirname(paths[0])) if paths else None
    if not paths:
        return
    texts, files = [], []
    if tree:
        ensure_state(tree)
        try:
            after = [check for check in profile_checks(tree) if check.after_edit]
        except ProfileError as error:
            after = []
            texts.append(f"tourikos-check: {error}")
        write(tree.path("globs"), "".join(pattern + "\n" for check in after for pattern in check.files or ("*",)))
        if not failed:
            # git names the worktree by its real path, and the harness may have reached it through a symlink
            inside = [os.path.relpath(path, tree.top) for path in map(os.path.realpath, paths)
                      if path.startswith(tree.top + "/")]
            files = [path for path in inside if any(matches(check, path) for check in after)]
            if not by_shell:
                mark_seen(tree, inside)
        epoch = record_edit(tree, data["session_id"], files)
        if epoch:
            start_runner(tree)
    # more files than that came from a formatter or a generator, and a syntax check of each would hold the hook
    if not failed and len(paths) <= SYNTAX_FILES:
        texts.extend(syntax_errors(paths))
    if files:
        open_findings = read_json(tree.path("last.json")).get("checks", {})
        expected = sum(float(read(os.path.join(tree.seconds, file_name(check)), 0))
                       for check, _ in checks_of_pass(tree, set(files), open_findings))
        if expected < TARGET_SECONDS:
            texts.append(wait_for_result(tree, data["session_id"], epoch, started + ANSWER_SECONDS))
        # the turn may end right after this hook: tell's Stop must find the runner's busy marker
        while int(read(tree.path("taken"), "0") or 0) < epoch and time.monotonic() < started + ANSWER_SECONDS:
            time.sleep(0.005)
    text = "\n".join(filter(None, texts))[:SENT_CHARS]
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": data["hook_event_name"], "additionalContext": text}}))


def check_command(names):
    tree = worktree_of(os.getcwd())
    if tree is None:
        print("tourikos-check: not inside a git worktree", file=sys.stderr)
        return 2
    ensure_state(tree)
    if names == ["--baseline"]:
        run(tree.top, True)
        return 0
    checks = profile_checks(tree)
    unknown = [name for name in names if name not in {check.name for check in checks}]
    if unknown:
        print(f"tourikos-check: no check named {', '.join(unknown)} in {tree.profile}; "
              f"it has: {', '.join(check.name for check in checks) or 'none'}", file=sys.stderr)
        return 2
    if not checks:
        print(f"tourikos-check: detection found no check in this repo. Add checks to {tree.profile}", file=sys.stderr)
        return 2
    failed = False
    for check in checks:
        if names and check.name not in names:
            continue
        result = evaluate(tree, check)
        tell_late(tree, None)
        noun = noun_of(check)
        if result.new:
            failed = True
            print("\n".join(new_lines(result, len(result.new))))
        else:
            print(f"{check.name}: no new {noun}s")
        if result.old:
            print(f"{count(result.old, noun)} {'was' if result.old == 1 else 'were'} there before you started.")
        if result.flaky:
            print(f"{count(len(result.flaky), 'flaky test')}, not counted as new: "
                  f"{'; '.join(shown(finding) for finding in result.flaky)}")
    return 1 if failed else 0


def profile_command(arguments):
    tree = worktree_of(os.getcwd())
    if tree is None:
        sys.exit("tourikos-profile: not inside a git worktree")
    if arguments[:1] == ["init"] and arguments[1:] in ([], ["--force"]):
        if os.path.exists(tree.profile) and arguments[1:] != ["--force"]:
            sys.exit(f"tourikos-profile: {tree.profile} exists; `tourikos-profile init --force` writes it again")
        os.makedirs(os.path.dirname(tree.profile), exist_ok=True)
        write(tree.profile, detect(tree))
    elif arguments:
        print("usage: tourikos-profile [init [--force]]", file=sys.stderr)
        return 2
    print(tree.profile)
    text = read(tree.profile)
    print("\n" + text.rstrip("\n") if text else "It doesn't exist yet: `tourikos-profile init` writes it.")
    return 0


def stop(*_):
    sys.exit(143)


if __name__ == "__main__":
    command, arguments = sys.argv[1], sys.argv[2:]
    signal.signal(signal.SIGTERM, stop)
    try:
        if command == "edit":
            edit(arguments[0])
        elif command == "run":
            run(arguments[0], False)
        elif command == "check":
            sys.exit(check_command(arguments))
        elif command == "profile":
            sys.exit(profile_command(arguments))
    except ProfileError as error:
        print(f"tourikos-{command}: {error}", file=sys.stderr)
        sys.exit(2)
