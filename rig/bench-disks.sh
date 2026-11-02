#!/usr/bin/env bash
MODULE=bench-disks
source "$(dirname "$(readlink -f "$0")")/../box/lib.sh"
source "$BOX_DIR/modules/10-data-disk/disk.sh"

[[ $# -gt 0 ]] || _usage_error "usage: sudo rig/bench-disks.sh <fs>=<device>...; <fs> is ext4, xfs, or zfs"

declare -A devices=() states=()
for argument in "$@"; do
  fs=${argument%%=*}
  [[ $argument == *=?* && ( $fs == ext4 || $fs == xfs || $fs == zfs ) ]] ||
    _usage_error "$argument is not <fs>=<device> with <fs> ext4, xfs, or zfs"
  [[ -z ${devices[$fs]+set} ]] || _usage_error "$fs is named twice"
  devices[$fs]=${argument#*=}
done

name_of() {
  if [[ $1 == zfs ]]; then echo bench; else echo "bench-$1"; fi
}

source_of() {
  if [[ $1 == zfs ]]; then echo bench; else readlink -f "${devices[$1]}"; fi
}

fstab_line_of() {
  if [[ $1 != zfs && ${states[$1]} == own ]]; then
    disk_fstab_line "${devices[$1]}" "$1" "/bench/$1"
  fi
}

for fs in ext4 xfs zfs; do
  [[ -n ${devices[$fs]+set} ]] || continue
  disk_state "${devices[$fs]}" "$fs" "$(name_of "$fs")"
  states[$fs]=$DISK_STATE
  disk_refuse_taken "/bench/$fs" "$(source_of "$fs")" "$(fstab_line_of "$fs")"
done

for fs in ext4 xfs zfs; do
  [[ -n ${devices[$fs]+set} ]] || continue
  disk_packages "$fs"
  if [[ ${states[$fs]} == blank ]]; then
    disk_create "${devices[$fs]}" "$fs" "$(name_of "$fs")" "/bench/$fs"
  fi
  disk_mount_root "${devices[$fs]}" "$fs" "$(name_of "$fs")" "/bench/$fs"
  if [[ $(stat -c %U "/bench/$fs") != "$TOURIKOS_USER" ]]; then
    chown "$TOURIKOS_USER:$TOURIKOS_GROUP" "/bench/$fs"
    changed "/bench/$fs is owned by $TOURIKOS_USER"
  fi
done
