set -Eeuo pipefail

BOX_DIR=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
MODULE_DIR=$(dirname "$(readlink -f "$0")")
MODULE=${MODULE:-${MODULE_DIR##*/}}
CHANGED=no
_USER_MANAGER_STALE=/run/tourikos-user-manager-stale
_APT_LISTS=cached

trap '_on_error $? "${BASH_SOURCE[0]##*/}" "$LINENO" "$BASH_COMMAND"' ERR

_on_error() {
  echo "error: $MODULE: $2:$3: $4 exited $1" >&2
}

_usage_error() {
  echo "error: $MODULE: $*" >&2
  exit 2
}

[[ $EUID -eq 0 ]] || _usage_error "run with sudo"
TOURIKOS_USER=${TOURIKOS_USER:-${SUDO_USER:-}}
[[ -n $TOURIKOS_USER && $TOURIKOS_USER != root ]] ||
  _usage_error "no box user: run with sudo from the box user's account, or set TOURIKOS_USER"
IFS=: read -r _ _ TOURIKOS_UID _ _ TOURIKOS_HOME _ < <(getent passwd "$TOURIKOS_USER" || true) ||
  _usage_error "the box user $TOURIKOS_USER doesn't exist"
[[ -d $TOURIKOS_HOME ]] || _usage_error "the box user $TOURIKOS_USER has no home folder"
TOURIKOS_GROUP=$(id -gn "$TOURIKOS_USER")
export TOURIKOS_USER TOURIKOS_UID TOURIKOS_GROUP TOURIKOS_HOME

changed() {
  CHANGED=yes
  echo "changed: $*"
}

note() {
  echo "note: $*"
}

die() {
  echo "error: $MODULE: $*" >&2
  exit 1
}

_ids() {
  local user=${1%%:*} group= uid gid
  [[ $1 != *:* ]] || group=${1#*:}
  uid=$(id -u "$user" 2>/dev/null) || die "unknown user $user"
  if [[ -n $group ]]; then
    gid=$(getent group "$group" | cut -d: -f3) || die "unknown group $group"
  else
    gid=$(id -g "$user")
  fi
  echo "$uid:$gid"
}

_meta_differs() {
  [[ $(stat -c '%a %u:%g' "$1") != "$(printf '%o' "$((8#$2))") $3" ]]
}

_install_file() {
  local source=$1 path=$2 mode=$3 ids=$4 label=$5 tmp
  if [[ -f $path && ! -L $path ]] && cmp -s "$source" "$path"; then
    rm -f "$source"
    if _meta_differs "$path" "$mode" "$ids"; then
      chmod "$mode" "$path"
      chown "$ids" "$path"
      _changed_file "$path" "$label"
    else
      CHANGED=no
    fi
    return 0
  fi
  tmp=$(mktemp "$(dirname "$path")/.${path##*/}.tourikos.XXXXXX")
  cat "$source" >"$tmp"
  rm -f "$source"
  chmod "$mode" "$tmp"
  chown "$ids" "$tmp"
  mv -fT "$tmp" "$path"
  _changed_file "$path" "$label"
}

# apt's lists and the box user's manager read these files only when they update or start.
_changed_file() {
  case $1 in
    /etc/apt/*) _APT_LISTS=stale ;;
    /etc/environment | /etc/systemd/user.conf.d/*) touch "$_USER_MANAGER_STALE" ;;
  esac
  changed "$2"
}

# Staged in /tmp, not next to the target: a temp file in the target's folder would move that
# folder's modification time even when nothing changed.
ensure_file() {
  local path=$1 mode=$2 ids staged
  ids=$(_ids "$3")
  staged=$(mktemp)
  cat >"$staged"
  _install_file "$staged" "$path" "$mode" "$ids" "$path"
}

ensure_copy() {
  local source=$1 path=$2 any=no
  ensure_file "$path" 755 root <"$source"
  if [[ $CHANGED == yes ]]; then any=yes; fi
  ensure_file "/etc/apt/apt.conf.d/90tourikos-${path##*/}" 644 root <<EOF
DPkg::Post-Invoke { "if [ -e $source ] && ! cmp -s $source $path; then install -m 755 $source $path.new && mv -fT $path.new $path; fi"; };
EOF
  if [[ $CHANGED == yes ]]; then any=yes; fi
  CHANGED=$any
}

ensure_dir() {
  local path=${1%/} mode=$2 ids
  ids=$(_ids "$3")
  if [[ -d $path && ! -L $path ]]; then
    if _meta_differs "$path" "$mode" "$ids"; then
      chmod "$mode" "$path"
      chown "$ids" "$path"
      changed "$path/"
    else
      CHANGED=no
    fi
    return 0
  fi
  mkdir "$path"
  chmod "$mode" "$path"
  chown "$ids" "$path"
  changed "$path/"
}

ensure_link() {
  local path=$1 target=$2
  if [[ -L $path && $(readlink "$path") == "$target" ]]; then
    CHANGED=no
    return 0
  fi
  ln -sfnT "$target" "$path"
  changed "$path -> $target"
}

ensure_absent() {
  local path=$1
  if [[ ! -e $path && ! -L $path ]]; then
    CHANGED=no
    return 0
  fi
  [[ -L $path || ! -d $path ]] || die "ensure_absent: $path is a folder"
  rm -f "$path"
  changed "removed $path"
}

_apt_get() {
  DEBIAN_FRONTEND=noninteractive apt-get -q -o DPkg::Lock::Timeout=600 "$@" >&2
}

_apt_update() {
  _apt_get update
  _APT_LISTS=fresh
}

ensure_packages() {
  local latest=no wanted=() package installed
  if [[ ${1:-} == --latest ]]; then
    latest=yes
    shift
  fi
  if [[ $latest == yes && $_APT_LISTS == stale ]]; then
    _apt_update
  fi
  for package in "$@"; do
    installed=$(dpkg-query -W -f='${db:Status-Status} ${Version}' "$package" 2>/dev/null || true)
    if [[ $installed != "installed "* ]] || [[ $latest == yes &&
      ${installed#installed } != "$(LC_ALL=C apt-cache policy "$package" | sed -n 's/^  Candidate: //p')" ]]; then
      wanted+=("$package")
    fi
  done
  if [[ ${#wanted[@]} -eq 0 ]]; then
    CHANGED=no
    return 0
  fi
  if [[ $_APT_LISTS != fresh ]]; then
    _apt_update
  fi
  _apt_get install -y "${wanted[@]}"
  changed "apt install ${wanted[*]}"
}

ensure_package_replacing() {
  local package=$1 replaced=$2 installed
  installed=$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)
  if [[ $installed == installed ]]; then
    CHANGED=no
    return 0
  fi
  if [[ $_APT_LISTS != fresh ]]; then
    _apt_update
  fi
  _apt_get install -y --allow-remove-essential "$package" "$replaced-"
  changed "apt install $package, replacing $replaced"
}

_unquote() {
  local value=$1
  if [[ $value =~ ^\"(.*)\"$ || $value =~ ^\'(.*)\'$ ]]; then
    value=${BASH_REMATCH[1]}
  fi
  printf '%s' "$value"
}

ensure_environment() {
  local file=/etc/environment pair key value line staged
  local -A wanted=() seen=()
  local order=() changed_keys=()
  for pair in "$@"; do
    [[ $pair =~ ^[A-Za-z_][A-Za-z0-9_]*= ]] || die "ensure_environment: $pair is not KEY=VALUE"
    key=${pair%%=*}
    value=${pair#*=}
    [[ $value != *[\"$'\n']* ]] || die "ensure_environment: the value of $key holds a quote or a newline"
    [[ -n ${wanted[$key]+set} ]] || order+=("$key")
    wanted[$key]=$value
  done
  staged=$(mktemp)
  if [[ -f $file ]]; then
    while IFS= read -r line || [[ -n $line ]]; do
      if [[ $line =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ && -n ${wanted[${BASH_REMATCH[1]}]+set} ]]; then
        key=${BASH_REMATCH[1]}
        value=$(_unquote "${BASH_REMATCH[2]}")
        seen[$key]=yes
        if [[ $value != "${wanted[$key]}" ]]; then
          line="$key=\"${wanted[$key]}\""
          changed_keys+=("$key")
        fi
      fi
      printf '%s\n' "$line" >>"$staged"
    done <"$file"
  fi
  for key in "${order[@]}"; do
    if [[ -z ${seen[$key]+set} ]]; then
      printf '%s="%s"\n' "$key" "${wanted[$key]}" >>"$staged"
      changed_keys+=("$key")
    fi
  done
  _install_file "$staged" "$file" 644 0:0 "$file (${changed_keys[*]})"
}

agent_memory_gib() {
  local kb all_but_t3s_reserve half
  kb=$(awk '$1 == "MemTotal:" { print $2 }' /proc/meminfo)
  all_but_t3s_reserve=$((kb / 1048576 - 4))
  half=$(((kb + 1048576) / 2097152))
  echo $((all_but_t3s_reserve > half ? all_but_t3s_reserve : half < 1 ? 1 : half))
}

ensure_module_env() {
  local pairs
  mapfile -t pairs <"$MODULE_DIR/env"
  ensure_environment "${pairs[@]//\$HOME/$TOURIKOS_HOME}"
}

ensure_login_shell() {
  local shell=$1
  if [[ $(getent passwd "$TOURIKOS_USER" | cut -d: -f7) == "$shell" ]]; then
    CHANGED=no
    return 0
  fi
  usermod -s "$shell" "$TOURIKOS_USER"
  touch "$_USER_MANAGER_STALE"
  changed "shell of $TOURIKOS_USER is $shell"
}

ensure_git_config() {
  local key=$1 current wanted value
  shift
  current=$(git config --system --get-all "$key") || [[ $? -eq 1 ]]
  wanted=$(printf '%s\n' "$@")
  if [[ $current == "$wanted" ]]; then
    CHANGED=no
    return 0
  fi
  git config --system --unset-all "$key" || [[ $? -eq 5 ]]
  for value in "$@"; do
    git config --system --add "$key" "$value"
  done
  changed "git config --system $key"
}

ensure_linger() {
  if [[ -e /var/lib/systemd/linger/$TOURIKOS_USER ]]; then
    CHANGED=no
  else
    loginctl enable-linger "$TOURIKOS_USER"
    changed "linger $TOURIKOS_USER"
  fi
  _start_user_manager
}

instructions_text() {
  local LC_ALL=C pretty fragment
  pretty=$(. /etc/os-release && echo "$PRETTY_NAME")
  printf '# This machine\n\nThis is a TourikOS box: %s, headless, set up for coding agents.\n' "$pretty"
  printf 'These notes cover what TourikOS changed; everything else is stock.\n'
  for fragment in /etc/tourikos/instructions.d/*.md; do
    [[ -f $fragment ]] || continue
    printf '\n%s\n' "$(cat "$fragment")"
  done
}

ensure_instructions() {
  local source=$MODULE_DIR/instructions.md text toml any=no
  [[ -f $source ]] || die "ensure_instructions: $source is missing"
  ensure_dir /etc/tourikos 755 root
  ensure_dir /etc/tourikos/instructions.d 755 root
  ensure_file "/etc/tourikos/instructions.d/$MODULE.md" 644 root <"$source"
  if [[ $CHANGED == yes ]]; then any=yes; fi
  ensure_dir /etc/claude-code 755 root
  ensure_dir /etc/codex 755 root
  text=$(mktemp)
  instructions_text >"$text"
  if grep -q "'''" "$text"; then
    die "ensure_instructions: the instructions hold ''', which would end Codex's TOML string"
  fi
  toml=$(mktemp)
  {
    echo "additional_developer_instructions = '''"
    cat "$text"
    echo "'''"
  } >"$toml"
  python3 -I -c '
import sys, tomllib
with open(sys.argv[1], "rb") as toml, open(sys.argv[2], encoding="utf-8", newline="") as text:
    sys.exit(tomllib.load(toml).get("additional_developer_instructions") != text.read())
' "$toml" "$text" || die "ensure_instructions: the TOML string doesn't equal the instructions"
  _install_file "$text" /etc/claude-code/CLAUDE.md 644 0:0 /etc/claude-code/CLAUDE.md
  if [[ $CHANGED == yes ]]; then any=yes; fi
  _install_file "$toml" /etc/codex/requirements.toml 644 0:0 /etc/codex/requirements.toml
  if [[ $CHANGED == yes ]]; then any=yes; fi
  CHANGED=$any
}

ensure_hooks() {
  local source=$MODULE_DIR/hooks.json claude codex any=no
  [[ -f $source ]] || die "ensure_hooks: $source is missing"
  ensure_dir /etc/tourikos 755 root
  ensure_dir /etc/tourikos/hooks.d 755 root
  ensure_file "/etc/tourikos/hooks.d/$MODULE.json" 644 root <"$source"
  if [[ $CHANGED == yes ]]; then any=yes; fi
  ensure_dir /etc/claude-code 755 root
  ensure_dir /etc/codex 755 root
  claude=$(mktemp)
  codex=$(mktemp)
  python3 -I -c '
import glob, json, sys, tomllib
folder, claude_path, codex_path = sys.argv[1:]
hooks = {"claude": {}, "codex": {}}
for path in sorted(glob.glob(f"{folder}/*.json")):
    try:
        with open(path, encoding="utf-8") as file:
            for harness, events in json.load(file).items():
                for event, groups in events.items():
                    if not isinstance(groups, list):
                        raise TypeError(f"{harness} {event} is not a list")
                    hooks[harness].setdefault(event, []).extend(groups)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        sys.exit(f"{path} is not a hook fragment: {error!r}")

def toml(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(map(toml, value)) + "]"
    return "{ " + ", ".join(f"{key} = {toml(item)}" for key, item in value.items()) + " }"

text = "[hooks]\n" + "".join(
    f"{event} = [\n" + "".join(f"  {toml(group)},\n" for group in groups) + "]\n"
    for event, groups in hooks["codex"].items())
try:
    same = tomllib.loads(text) == {"hooks": hooks["codex"]}
except tomllib.TOMLDecodeError:
    same = False
if not same:
    sys.exit("the Codex hooks of the fragments have no TOML form:\n" + text)
with open(claude_path, "w", encoding="utf-8") as file:
    file.write(json.dumps({"hooks": hooks["claude"]}, indent=2) + "\n")
with open(codex_path, "w", encoding="utf-8") as file:
    file.write(text)
' /etc/tourikos/hooks.d "$claude" "$codex" || die "ensure_hooks: can't build the hook files from /etc/tourikos/hooks.d"
  _install_file "$claude" /etc/claude-code/managed-settings.json 644 0:0 /etc/claude-code/managed-settings.json
  if [[ $CHANGED == yes ]]; then any=yes; fi
  _install_file "$codex" /etc/codex/config.toml 644 0:0 /etc/codex/config.toml
  if [[ $CHANGED == yes ]]; then any=yes; fi
  CHANGED=$any
}

_skill_field() {
  local line seen=no
  while IFS= read -r line; do
    if [[ $seen == no ]]; then
      [[ $line == --- ]] || return 0
      seen=yes
    elif [[ $line == --- ]]; then
      return 0
    elif [[ $line == "$2: "* ]]; then
      printf '%s' "${line#"$2: "}"
      return 0
    fi
  done <"$1"
}

ensure_skill() {
  local source=${1%/} name dir root target relative description any=no LC_ALL=C
  name=${source##*/}
  [[ -f $source/SKILL.md ]] || die "ensure_skill: $source/SKILL.md is missing"
  description=$(_skill_field "$source/SKILL.md" description)
  [[ $(_skill_field "$source/SKILL.md" name) == "$name" && -n $description && ${#description} -le 300 ]] ||
    die "ensure_skill: $source/SKILL.md needs name: $name and a one-line description of at most 300 bytes"
  for dir in /etc/claude-code /etc/claude-code/.claude /etc/claude-code/.claude/skills /etc/codex /etc/codex/skills; do
    ensure_dir "$dir" 755 root
    if [[ $CHANGED == yes ]]; then any=yes; fi
  done
  for root in /etc/claude-code/.claude/skills /etc/codex/skills; do
    target=$root/$name
    ensure_dir "$target" 755 root
    if [[ $CHANGED == yes ]]; then any=yes; fi
    while IFS= read -r -d '' relative; do
      if [[ -d $target/$relative && ! -d $source/$relative ]] ||
        [[ ! -d $target/$relative && ! -f $source/$relative ]]; then
        rm -rf "${target:?}/$relative"
        changed "removed $target/$relative"
        any=yes
      fi
    done < <(find "$target" -mindepth 1 -depth -printf '%P\0')
    while IFS= read -r -d '' relative; do
      if [[ -d $source/$relative ]]; then
        ensure_dir "$target/$relative" 755 root
      else
        ensure_file "$target/$relative" 644 root <"$source/$relative"
      fi
      if [[ $CHANGED == yes ]]; then any=yes; fi
    done < <(find "$source" -mindepth 1 -printf '%P\0')
  done
  CHANGED=$any
}

as_user() {
  local shell env
  shell=$(getent passwd "$TOURIKOS_USER" | cut -d: -f7)
  env=(HOME="$TOURIKOS_HOME" USER="$TOURIKOS_USER" LOGNAME="$TOURIKOS_USER" SHELL="$shell" LANG=C.UTF-8
    PATH="$TOURIKOS_HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
  if [[ -e /run/user/$TOURIKOS_UID/bus ]]; then
    env+=(XDG_RUNTIME_DIR="/run/user/$TOURIKOS_UID"
      DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$TOURIKOS_UID/bus")
  fi
  runuser -u "$TOURIKOS_USER" -- env -i -C "$TOURIKOS_HOME" "${env[@]}" "$@"
}

_start_user_manager() {
  systemctl start "user@$TOURIKOS_UID.service"
  [[ -S /run/user/$TOURIKOS_UID/bus ]] || die "the user manager of $TOURIKOS_USER started without its bus"
}

user_systemctl() {
  _start_user_manager
  as_user systemctl --user "$@"
}

in_user_manager() {
  _start_user_manager
  as_user systemd-run --user --wait --pipe --quiet --collect --expand-environment=no \
    -p RuntimeMaxSec=300 "$@"
}

in_world() {
  local dir=$PWD
  if [[ ${1:-} == -C ]]; then
    dir=$2
    shift 2
  fi
  in_user_manager env -C "$dir" /usr/local/bin/tourikos-world "$@"
}

_CHECK_OK=0
_CHECK_FAILED=0
_CHECK_SKIPPED=0

_fail() {
  echo "FAIL: $1"
  if [[ -n $2 ]]; then
    sed 's/^/    /' <<<"$2"
  fi
  _CHECK_FAILED=$((_CHECK_FAILED + 1))
}

assert() {
  local _description=$1 _output
  shift
  if _output=$("$@" 2>&1); then
    echo "ok: $_description"
    _CHECK_OK=$((_CHECK_OK + 1))
  else
    _fail "$_description" "$_output"
  fi
}

assert_match() {
  local _description=$1 _regex=$2 _output _status=0
  shift 2
  _output=$("$@" 2>&1) || _status=$?
  if [[ $_status -eq 0 && $_output =~ $_regex ]]; then
    echo "ok: $_description"
    _CHECK_OK=$((_CHECK_OK + 1))
  elif [[ $_status -ne 0 ]]; then
    _fail "$_description" "$_output"$'\n'"(exit $_status)"
  else
    _fail "$_description" "$_output"$'\n'"(no match for $_regex)"
  fi
}

skip() {
  echo "skip: $1 ($2)"
  _CHECK_SKIPPED=$((_CHECK_SKIPPED + 1))
}

prints_nothing() {
  local _output
  _output=$("$@" 2>&1)
  [[ -z $_output ]] || { printf '%s\n' "$_output"; return 1; }
}

finish() {
  echo "$_CHECK_OK ok, $_CHECK_FAILED failed, $_CHECK_SKIPPED skipped"
  exit $((_CHECK_FAILED > 0))
}

# Named after $$, which a $(user_tmpdir) subshell shares with its script, so the script's
# EXIT trap finds and removes it.
world_pid() {
  { grep -hsE "^NSpid:[[:space:]][0-9]+[[:space:]]$1([[:space:]]|\$)" /proc/[0-9]*/status || true; } | cut -f 2
}

user_tmpdir() {
  as_user mkdir -p "$TOURIKOS_HOME/.cache/tourikos-check"
  as_user mktemp -d "$TOURIKOS_HOME/.cache/tourikos-check/$$.XXXXXX"
}

_remove_user_tmpdirs() {
  local dir
  if [[ -d $TOURIKOS_HOME/.cache/tourikos-check ]]; then
    for dir in "$TOURIKOS_HOME/.cache/tourikos-check/$$".*; do
      if [[ -d $dir ]]; then _t3_teardown "$dir"; fi
    done
    find "$TOURIKOS_HOME/.cache/tourikos-check" -mindepth 1 -maxdepth 1 -name "$$.*" -exec rm -rf {} +
  fi
}

trap _remove_user_tmpdirs EXIT

_AGENT_NOTTY='
snapshot=$(mktemp)
trap "rm -f \"$snapshot\"" EXIT
bash -lc "export -p" </dev/null 2>/dev/null |
  grep -vE "^declare -x (PWD|OLDPWD|SHLVL|_|GIT_EDITOR|CLAUDECODE|AWKPATH|AWKLIBPATH)(=|\$)" >"$snapshot"
GIT_EDITOR=true CLAUDECODE=1 timeout 10 setsid -w bash -c "source \"\$0\"; eval \"\$1\"" "$snapshot" "$1" </dev/null
'

_AGENT_PTY='
export TOURIKOS_AGENT_COMMAND=$1
timeout 10 script -qefc "command=\$TOURIKOS_AGENT_COMMAND; unset TOURIKOS_AGENT_COMMAND; exec bash -lc \"\$command\"" /dev/null < <(sleep infinity) |
  tr -d "\r"
exit "${PIPESTATUS[0]}"
'

run_as_agent() {
  case $1 in
    notty) in_user_manager bash -c "$_AGENT_NOTTY" run_as_agent "$2" ;;
    pty) in_user_manager bash -c "$_AGENT_PTY" run_as_agent "$2" ;;
    *) die "run_as_agent: the mode is notty or pty, not $1" ;;
  esac
}

run_in_shell() {
  case $1 in
    bare)
      as_user env -i HOME="$TOURIKOS_HOME" PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
        bash -c "$2"
      ;;
    *) run_as_agent "$1" "$2" ;;
  esac
}

assert_in_shells() {
  local shells=$1 description=$2 regex=$3 command=$4 shell dir
  for shell in $shells; do
    dir=$(user_tmpdir)
    assert_match "$description [$shell]" "$regex" run_in_shell "$shell" "cd $dir && $command"
  done
}

claude_probe() {
  local config_dir=$1 command=$2 log=$3 port_file stub port output status=0
  port_file=$(mktemp)
  python3 -I "$BOX_DIR/stub/anthropic.py" "$log" "$command" >"$port_file" 2>/dev/null &
  stub=$!
  for _ in {1..100}; do
    if [[ -s $port_file ]]; then break; fi
    sleep 0.1
  done
  port=$(head -n 1 "$port_file")
  rm -f "$port_file"
  if [[ ! $port =~ ^[0-9]+$ ]]; then
    kill "$stub" 2>/dev/null || true
    die "claude_probe: the Anthropic stub didn't start"
  fi
  as_user mkdir -p "$config_dir/work"
  output=$(in_user_manager env -C "$config_dir/work" ANTHROPIC_BASE_URL="http://127.0.0.1:$port" \
    ANTHROPIC_API_KEY=tourikos-check CLAUDE_CONFIG_DIR="$config_dir" \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1 \
    timeout 120 "$TOURIKOS_HOME/.local/bin/claude" -p 'Run the tool call.' --model claude-haiku-5-5 \
    --no-session-persistence --allowedTools Bash 2>&1) || status=$?
  kill "$stub" 2>/dev/null || true
  wait "$stub" 2>/dev/null || true
  if [[ $status -ne 0 ]]; then
    printf 'claude_probe: Claude Code exited %s\n%s\n' "$status" "$output" >&2
    return "$status"
  fi
  python3 -I -c '
import json, sys
for line in open(sys.argv[1], encoding="utf-8"):
    for message in (json.loads(line).get("body") or {}).get("messages", []):
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_result":
                result = block.get("content")
                if isinstance(result, list):
                    result = "".join(part.get("text", "") for part in result if part.get("type") == "text")
                print(result)
                sys.exit(0)
sys.exit("claude_probe: Claude Code sent no tool result")
' "$log"
}

codex_prompt() {
  in_user_manager env -C "$1" CODEX_HOME="$1" timeout 60 "$TOURIKOS_HOME/.local/bin/codex" \
    debug prompt-input 'tourikos check'
}

_t3_agent_slices() {
  user_systemctl list-units --plain --no-legend 'app-t3code-agents-*.slice' | awk '{ print $1 }' | sort
}

_t3_teardown() {
  local dir=$1 slices=()
  [[ -f $dir/t3-unit ]] || return 0
  if [[ -f $dir/t3-slices ]]; then
    mapfile -t slices < <(comm -13 "$dir/t3-slices" <(_t3_agent_slices))
  fi
  user_systemctl stop "$(cat "$dir/t3-unit")" "${slices[@]}" 2>/dev/null || true
  pkill -f -- "$dir/(anthropic|openai)\.log" 2>/dev/null || true
  rm -f "$dir/t3-unit"
}

skill_in_t3_prompts() {
  local name=$1 bin=$TOURIKOS_HOME/.local/bin dir t3_home repo description kind port unit
  local stubs=() ports=() results=() provider model
  description=$(_skill_field "/etc/claude-code/.claude/skills/$name/SKILL.md" description)
  [[ -n $description ]] || { echo "/etc/claude-code/.claude/skills/$name/SKILL.md has no description"; return 1; }
  dir=$(user_tmpdir)
  unit=tourikos-check-$MODULE-t3-$$.service
  echo "$unit" >"$dir/t3-unit"
  t3_home=$dir/t3
  repo=$dir/repo
  as_user mkdir -p "$t3_home/userdata" "$repo"
  as_user git -C "$repo" init -q
  as_user git -C "$repo" -c user.name=check -c user.email=check@tourikos commit -q --allow-empty -m init
  echo '[[]]' | as_user tee "$dir/text.json" >/dev/null
  for kind in anthropic openai; do
    python3 -I "$BOX_DIR/stub/$kind.py" "$dir/$kind.log" "$dir/text.json" >"$dir/$kind.port" 2>/dev/null &
    stubs+=($!)
  done
  for _ in {1..100}; do
    if [[ -s $dir/anthropic.port && -s $dir/openai.port ]]; then break; fi
    sleep 0.1
  done
  ports=("$(head -n 1 "$dir/anthropic.port")" "$(head -n 1 "$dir/openai.port")")
  port=$(python3 -I -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
  # Claude Code runs in a world, so it reaches its stub through host.docker.internal; Codex's
  # app-server runs outside one, so it uses 127.0.0.1.
  python3 -I -c '
import json, sys
box, anthropic, openai = sys.argv[1:]
instances = {name: value for name, value in json.load(open(box))["providerInstances"].items()
             if name in ("claudeAgent", "codex")}
instances["claudeAgent"]["environment"] = instances["claudeAgent"].get("environment", []) + [
    {"name": key, "value": value} for key, value in {
        "ANTHROPIC_BASE_URL": f"http://host.docker.internal:{anthropic}", "ANTHROPIC_API_KEY": "tourikos-check",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1"}.items()]
instances["codex"].setdefault("config", {})["customModels"] = ["tourikos-stub"]
instances["codex"].setdefault("config", {})["launchArgs"] = (
    "-c model_provider=stub -c model_providers.stub.name=stub "
    f"-c model_providers.stub.base_url=http://127.0.0.1:{openai}/v1 -c model_providers.stub.wire_api=responses")
print(json.dumps({"providerInstances": instances}, indent=2))
' "$TOURIKOS_HOME/.t3/userdata/settings.json" "${ports[@]}" | as_user tee "$t3_home/userdata/settings.json" >/dev/null
  _t3_agent_slices >"$dir/t3-slices"
  as_user systemd-run --user --quiet --collect --expand-environment=no --unit="$unit" \
    --working-directory="$repo" --setenv=T3CODE_HOME="$t3_home" \
    --setenv=PATH="$bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    "$bin/t3" serve --base-dir "$t3_home" --port "$port" --host 127.0.0.1 --no-browser
  for _ in {1..300}; do
    if [[ -s $t3_home/userdata/server-runtime.json ]]; then break; fi
    sleep 0.1
  done
  as_user env T3CODE_HOME="$t3_home" "$bin/t3" project add --base-dir "$t3_home" "$repo" >/dev/null
  for provider in claudeAgent:claude-haiku-5-5 codex:tourikos-stub; do
    model=${provider#*:}
    provider=${provider%%:*}
    results+=("$(as_user env T3CODE_HOME="$t3_home" timeout 180 "$bin/t3" thread start --base-dir "$t3_home" \
      --provider "$provider" --model "$model" --wait --json "$repo" 'Say hi.' 2>&1)")
  done
  _t3_teardown "$dir"
  wait "${stubs[@]}" 2>/dev/null || true
  python3 -I -c '
import json, sys
name, description = sys.argv[1:3]

def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)

failed = False
for harness, result, log in (("Claude Code", sys.argv[3], sys.argv[5]), ("Codex", sys.argv[4], sys.argv[6])):
    try:
        status = json.loads(result).get("status")
    except ValueError:
        status = None
    try:
        bodies = [json.loads(line).get("body") for line in open(log, encoding="utf-8")]
    except FileNotFoundError:
        bodies = []
    held = sum(all(word in "\n".join(strings(body)) for word in (name, description)) for body in bodies)
    if status != "completed" or not held:
        failed = True
        print(f"{harness}: {held} of {len(bodies)} requests hold the name and the description; the thread printed:")
        print(result)
sys.exit(failed)
' "$name" "$description" "${results[@]}" "$dir/anthropic.log" "$dir/openai.log"
}

_select_modules() {
  local LC_ALL=C all=() dir name argument found
  local -A wanted=()
  for dir in "$BOX_DIR"/modules/[0-9][0-9]-*/; do
    if [[ -d $dir ]]; then
      dir=${dir%/}
      all+=("${dir##*/}")
    fi
  done
  MODULES=()
  if [[ $# -eq 0 ]]; then
    MODULES=("${all[@]}")
    return 0
  fi
  for argument in "$@"; do
    found=no
    for name in "${all[@]}"; do
      if [[ $argument == "$name" || $argument == "${name:3}" ]]; then
        wanted[$name]=yes
        found=yes
      fi
    done
    [[ $found == yes ]] || _usage_error "unknown module $argument; the modules are: ${all[*]:-none}"
  done
  for name in "${all[@]}"; do
    if [[ -n ${wanted[$name]+set} ]]; then
      MODULES+=("$name")
    fi
  done
}

_now() {
  echo "${EPOCHREALTIME//[.,]/}"
}

_seconds_since() {
  local elapsed=$(($(_now) - $1))
  printf '%d.%d' $((elapsed / 1000000)) $((elapsed / 100000 % 10))
}

_count() {
  if [[ $1 -eq 1 ]]; then
    echo "1 $2"
  else
    echo "$1 $2s"
  fi
}
