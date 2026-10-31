#!/usr/bin/env bash
set -euo pipefail

VAGRANT_CWD=$(cd "$(dirname "$0")" && pwd)
export VAGRANT_CWD
VM_NAME=tourikos-test
MIRRORS=$VAGRANT_CWD/mirrors
MIRRORS_TSV=$VAGRANT_CWD/mirrors.tsv

usage() {
  cat >&2 <<EOF
Usage: vm/vm.sh <command>
  mirrors        clone or update the bare repo mirrors on the host
  create         create the VM, provision it, and save the clean snapshot
  reset [name]   restore a snapshot (default clean) and boot it
  boot           boot it as it is, without a restore (keeps a crashed run's results)
  run <command>  run a command in the VM over ssh, without a terminal
  save <name>    halt the VM and save or replace snapshot <name>
  halt           shut the VM down
  status         show the VM's state and snapshots
  destroy        delete the VM, its disks, and its snapshots
EOF
  exit 2
}

in_scope() {
  local op=$1
  shift
  systemd-run --user --scope --quiet --collect --expand-environment=no --unit="tourikos-vm-$op-$(date +%s%N)" "$@"
}

timed() {
  local label=$1 start=$SECONDS
  shift
  "$@"
  echo "== $label: $((SECONDS - start)) s"
}

refuse_if_vboxsvc_in_session() {
  local pid scope
  for pid in $(pgrep -u "$(id -u)" -x VBoxSVC); do
    scope=$(cut -d: -f3 "/proc/$pid/cgroup" 2>/dev/null) || continue
    if [[ $scope == */t3code-* ]]; then
      echo "VBoxSVC (pid $pid) runs inside an agent session: $scope" >&2
      echo "A VM started now would join that session and die with it. Wait until that VBoxSVC exits." >&2
      exit 1
    fi
  done
}

mirrors() {
  local name url
  mkdir -p "$MIRRORS"
  while read -r -u 3 name url; do
    if [[ -d $MIRRORS/$name.git ]]; then
      echo "== update $name"
      git -C "$MIRRORS/$name.git" remote update --prune
    else
      echo "== clone $name"
      git clone --mirror "$url" "$MIRRORS/$name.git"
    fi
  done 3<"$MIRRORS_TSV"
}

mirror_missing() {
  local name _
  while read -r name _; do
    [[ -d $MIRRORS/$name.git ]] || return 0
  done <"$MIRRORS_TSV"
  return 1
}

create() {
  refuse_if_vboxsvc_in_session
  local vms
  vms=$(in_scope create VBoxManage list vms)
  if [[ $vms == *"\"$VM_NAME\""* ]]; then
    echo "A VirtualBox VM named $VM_NAME exists already. Use reset, or destroy it from the checkout that created it." >&2
    exit 1
  fi
  if mirror_missing; then
    timed mirrors mirrors
  fi
  timed "vagrant up" in_scope create vagrant up
  save clean
}

save() {
  timed "vagrant halt" in_scope save vagrant halt
  timed "vagrant snapshot save $1" in_scope save vagrant snapshot save --force "$1"
}

reset() {
  refuse_if_vboxsvc_in_session
  timed "vagrant snapshot restore $1" in_scope reset vagrant snapshot restore --no-provision "$1"
}

case ${1:-} in
  mirrors) mirrors ;;
  create) create ;;
  reset) reset "${2:-clean}" ;;
  boot)
    refuse_if_vboxsvc_in_session
    timed "vagrant up" in_scope boot vagrant up --no-provision
    ;;
  run)
    [[ $# -ge 2 ]] || usage
    shift
    in_scope run vagrant ssh --no-tty -c "$*"
    ;;
  save)
    [[ $# -eq 2 ]] || usage
    save "$2"
    ;;
  halt) in_scope halt vagrant halt ;;
  status)
    in_scope status vagrant status
    in_scope status vagrant snapshot list
    ;;
  destroy) in_scope destroy vagrant destroy -f ;;
  *) usage ;;
esac
