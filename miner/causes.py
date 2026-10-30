import re

ANSWER_FAMILIES = {
    "pnpm outdated",
    "npm outdated",
    "grep",
    "rg",
    "egrep",
    "fgrep",
    "diff",
    "cmp",
    "test",
    "[",
    "[[",
    "git diff",
    "pgrep",
    "which",
    "command",
    "type",
}

QUICK = {
    "read",
    "cat",
    "sed",
    "head",
    "tail",
    "ls",
    "grep",
    "rg",
    "wc",
    "mkdir",
    "pwd",
    "date",
    "nl",
    "awk",
    "sort",
    "uniq",
    "cut",
    "tr",
    "jq",
    "find",
    "stat",
    "file",
    "basename",
    "dirname",
    "realpath",
    "readlink",
    "touch",
    "chmod",
    "tee",
    "xargs",
    "git status",
    "git branch",
    "git log",
    "git rev-parse",
    "git diff",
    "git show",
    "which",
    "rm",
    "cp",
    "mv",
    "ln",
}
TOOL_MESSAGE = re.compile(
    r"^(?:/\S*/)?(?:bash|sh|cd|cat|sed|head|tail|ls|grep|egrep|rg|ugrep|wc|nl|find|awk|jq|sort|cut|tr|stat|mkdir|rm|cp|mv"
    r"|ln|touch|chmod|xargs|tee|realpath|readlink|date|git|fatal|error)(?:: line \d+)?: .*$",
    re.M,
)

RULES = [
    (
        "interrupted or rejected by user",
        "harness",
        r"doesn't want to proceed|Request interrupted by user|interrupted before a r|rejected by user|user denied",
    ),
    ("file changed since read", "harness", r"modified since read|has been modified s"),
    ("file not read before edit", "harness", r"File has not been read yet"),
    (
        "edit text not found",
        "agent",
        r"String to replace not found|apply_patch verification failed|Failed to find expected lines|Invalid patch",
    ),
    (
        "rejected by harness",
        "harness",
        r"<tool_use_error>|Rejected\(|blocked by policy|failed to parse function arguments|Blocked: |is not running|No task found|isolated in the worktree|was deleted; shell cwd|exceeds maximum allowed tokens|has no active turn",
    ),
    ("authentication required", "environment", r"Authentication required|401 Unauthorized|not logged in|gh auth login"),
    (
        "browser automation failed",
        "environment",
        r"Preview automation|Preview snapshot failed|preview automation host|Browser is not available|No browser is available|Browser Use|Debugger unattached|browserType\.launch|Target page, context or browser has been closed|Executable doesn't exist",
    ),
    (
        "port already in use",
        "environment",
        r"EADDRINUSE|address already in use|port \d+ is (?:already )?in use|Port \d+ is in use",
    ),
    ("command not found", "environment", r"command not found|: not found\b|exit code 127|ENOENT.*spawn"),
    (
        "missing dependency",
        "environment",
        r"Cannot find module|ModuleNotFoundError|No module named|ERR_MODULE_NOT_FOUND|Cannot find package|could not resolve dependencies|node_modules missing",
    ),
    ("read-only filesystem", "environment", r"Read-only file system|EROFS"),
    (
        "permission denied",
        "environment",
        r"Permission denied|EACCES|Operation not permitted|EPERM|permission denied|You do not have permission|\"status\":\"403\"|HTTP 403",
    ),
    ("docker unavailable", "environment", r"Cannot connect to the Docker daemon|docker daemon"),
    (
        "network failure",
        "environment",
        r"Could not resolve host|ECONNREFUSED|Connection refused|ETIMEDOUT|Network is unreachable|getaddrinfo|ENOTFOUND|Temporary failure in name resolution|Failed to connect|host not found|Couldn't connect|Transport send error|Could not connect",
    ),
    ("gh deprecated-API error", "environment", r"Projects \(classic\) is being deprecated"),
    ("out of memory", "environment", r"out of memory|heap out of memory|ENOMEM"),
    ("lock held", "environment", r"index\.lock|Could not get lock|Unable to create .*\.lock|EBUSY|database is locked"),
    (
        "waiting for input",
        "environment",
        r"not a tty|not a TTY|Inappropriate ioctl|Press any key|\[y/N\]|\(y/n\)|EOF when reading a line|ssh_askpass|Host key verification failed",
    ),
    ("check reported failure", "work", r"UNMET"),
    (
        "timed out",
        "environment",
        r"timed out|Timed out|TimeoutError|exit code 124|Timeout \d+ms exceeded|was not visible within",
    ),
    ("killed by signal", "environment", r"\bKilled\b|exit code (?:129|13\d|14\d)\b"),
    ("disk full", "environment", r"No space left"),
    (
        "merge conflict",
        "work",
        r"CONFLICT \(|Could not apply|Merge conflict|needs merge|not possible because you have unmerged|CONFLICTING|not mergeable",
    ),
    (
        "working directory deleted",
        "environment",
        r"getcwd: cannot access parent|error retrieving current directory",
    ),
    ("not a git repository", "agent", r"not a git repository"),
    ("database query error", "agent", r"ERROR:\s+(?:column|relation|operator|function|syntax error)"),
    (
        "path not found",
        "agent",
        r"No such file or directory|(?i:file|path|directory|folder)\b[^\n]{0,120}does not exist|cannot access|ENOENT|not found: |did not match any file|Not a directory|Is a directory|was not found|(?i:no such directory)",
    ),
    (
        "bad command usage",
        "agent",
        r"unknown option|unrecognized (?:arguments|option)|invalid option|illegal option|Usage:|usage:|unexpected argument|invalid context|unknown flag|unknown command|invalid argument|is not valid|not supported|unexpected_keyword_argument|Pass either",
    ),
    ("shell syntax error", "agent", r"syntax error near|unexpected EOF|unterminated|bad substitution"),
    (
        "test failure",
        "work",
        r"\bFAIL\b|failed tests?|Tests?:.*failed|AssertionError|assert.*failed|Test Suites:.*failed|FAILURES|There (?:was|were) \d+ failures?|Tests run:.*Failures: [1-9]|UNMET|\bexpected\b.*\b(?:got|received|but was)\b",
    ),
    (
        "type or compile error",
        "work",
        r"error TS\d+|does not exist on type|COMPILATION ERROR|cannot find symbol|error\[E\d+\]|SyntaxError|TypeError|compilation failed|Found \d+ errors?",
    ),
    ("lint error", "work", r"eslint|ruff|\d+ problems? \(|Prettier|Code style issues|formatting issues"),
    (
        "build failure",
        "work",
        r"BUILD FAILURE|Build failed|ERR_PNPM|npm ERR!|error Command failed|ELIFECYCLE|\[ERROR\]|failed to select a version|could not compile",
    ),
    ("script error", "agent", r"Traceback|Uncaught|at .*\(.*:\d+:\d+\)|Error: |error: |fatal: |\w: error\b"),
    (
        "check reported failure",
        "work",
        r"(?i)\bfail(?:ed|ure|s)?\b|Issues with peer dependencies|unmet peer|Found outdated dependencies",
    ),
]
COMPILED = [(cause, kind, re.compile(pattern)) for cause, kind, pattern in RULES]


def classify(call):
    reads_only = (
        call.exit_code is not None
        and bool(call.steps)
        and all(step in QUICK or step in ANSWER_FAMILIES for step in call.steps)
    )
    tool_messages = "\n".join(TOOL_MESSAGE.findall(call.error))
    if call.exit_code == 1 and reads_only and not tool_messages:
        return "non-zero exit as an answer", "not a failure"
    text = tool_messages if reads_only else call.error
    text += f"\nexit code {call.exit_code}" if call.exit_code is not None else ""
    for cause, kind, pattern in COMPILED:
        if pattern.search(text):
            return cause, kind
    if call.exit_code is not None and re.search(r"(?:2|&)>\s*/dev/null", call.command):
        return "errors silenced by the command", "not a failure"
    if call.exit_code is not None and re.search(r"(?:^|\s)(?:\d?>>?|&>)\s*(?!&|/dev/null)\S", call.command):
        return "output redirected to a file", "unknown"
    if call.exit_code is not None:
        return "non-zero exit, no error message", "unknown"
    return "unclassified", "unclassified"
