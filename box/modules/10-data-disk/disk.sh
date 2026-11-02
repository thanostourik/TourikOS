# Shared by 10-data-disk and rig/bench-disks.sh. Source it after box/lib.sh.

disk_pool_vdev() {
  local pool=$1 vdevs
  vdevs=$(zpool list -HPLv "$pool" 2>/dev/null | awk -F'\t' 'NR > 1 && $2 ~ /^\// { print $2 }') || return 1
  [[ -n $vdevs && $vdevs != *$'\n'* ]] || return 1
  echo "$vdevs"
}

disk_holds_pool() {
  local device=$1 pool=$2 vdev
  command -v zpool >/dev/null || return 1
  vdev=$(disk_pool_vdev "$pool") || return 1
  [[ $vdev -ef $device || $(lsblk -dno PKNAME "$vdev") == "$(lsblk -dno KNAME "$device")" ]]
}

disk_describe() {
  local type label described=
  while IFS=, read -r type label; do
    described+="${described:+, }$type${label:+ labelled $label}"
  done <<<"$1"
  echo "$described"
}

# Sets DISK_STATE to blank or own, or dies before anything changed.
# own: an ext4 or XFS filesystem labelled <name>, or the imported ZFS pool <name> on this device.
disk_state() {
  local device=$1 fs=$2 name=$3 signatures children mounts
  [[ -b $device ]] || die "$device is not a block device"
  if [[ $fs == zfs ]] && disk_holds_pool "$device" "$name"; then
    DISK_STATE=own
    return 0
  fi
  signatures=$(wipefs --no-act --noheadings --parsable --output TYPE,LABEL "$device" | LC_ALL=C sort -u)
  children=$(lsblk -nro NAME "$device" | tail -n +2 | paste -sd ' ')
  if [[ $fs != zfs && $signatures == "$fs,$name" && -z $children ]]; then
    DISK_STATE=own
    return 0
  fi
  [[ -z $children ]] || die "$device holds other devices: $children"
  mounts=$(findmnt -rno MAJ:MIN,TARGET |
    awk -v device="$(lsblk -dno MAJ:MIN "$device" | tr -d ' ')" '$1 == device { print $2 }' | paste -sd ' ')
  [[ -z $mounts ]] || die "$device is mounted at $mounts"
  if swapon --noheadings --show=NAME | grep -qxF "$(readlink -f "$device")"; then
    die "$device is swap"
  fi
  if [[ -n $signatures ]]; then
    if awk -F, -v name="$name" '$2 == name { found = 1 } END { exit !found }' <<<"$signatures"; then
      die "$device holds $(disk_describe "$signatures"), not $fs"
    fi
    die "$device holds $(disk_describe "$signatures")"
  fi
  DISK_STATE=blank
}

disk_create() {
  local device=$1 fs=$2 name=$3 root=$4
  case $fs in
    ext4) mkfs.ext4 -q -L "$name" -E lazy_itable_init=0,lazy_journal_init=0 "$device" ;;
    xfs) mkfs.xfs -q -L "$name" "$device" ;;
    zfs) zpool create -o ashift=12 -m "$root" "$name" "$device" ;;
  esac
  udevadm settle
  changed "created $fs $name on $device"
}

disk_packages() {
  case $1 in
    xfs) ensure_packages xfsprogs ;;
    zfs) ensure_packages zfsutils-linux ;;
  esac
}

disk_fstab_conflict() {
  local target=$1 line=$2
  awk -v target="$target" -v line="$line" '$1 !~ /^#/ && $2 == target && $0 != line { found = 1 } END { exit !found }' /etc/fstab
}

# Dies unless <target> is free for <source>: no other mount there, and no other /etc/fstab line for it.
# <line> is the /etc/fstab line wanted there, or empty when none is.
disk_refuse_taken() {
  local target=$1 source=$2 line=$3 current
  current=$(findmnt -rno SOURCE -M "$target" | tail -n 1) || true
  if [[ -n $current && $current != "$source" ]]; then
    die "$target is already a mount point of $current"
  fi
  if disk_fstab_conflict "$target" "$line"; then
    die "/etc/fstab already mounts something else on $target"
  fi
}

ensure_fstab() {
  local line=$1 target
  target=$(awk '{ print $2 }' <<<"$line")
  if grep -qxF "$line" /etc/fstab; then
    CHANGED=no
    return 0
  fi
  if disk_fstab_conflict "$target" "$line"; then
    die "/etc/fstab already mounts something else on $target"
  fi
  { cat /etc/fstab; echo "$line"; } | ensure_file /etc/fstab 644 root
  systemctl daemon-reload
}

disk_fstab_line() {
  local device=$1 fs=$2 target=$3 uuid pass=2
  uuid=$(blkid -p -s UUID -o value "$device")
  [[ -n $uuid ]] || die "$device has no filesystem UUID"
  if [[ $fs == xfs ]]; then
    pass=0
  fi
  echo "UUID=$uuid $target $fs defaults 0 $pass"
}

ensure_mounted() {
  local target=$1 source=$2
  if [[ $(findmnt -rno SOURCE -M "$target" | tail -n 1) == "$source" ]]; then
    CHANGED=no
    return 0
  fi
  mount "$target"
  changed "mounted $target"
}

# Mounts the filesystem at <root>: by UUID in /etc/fstab for ext4 and XFS, as the pool's root for ZFS.
disk_mount_root() {
  local device=$1 fs=$2 name=$3 root=$4
  if [[ $fs == zfs ]]; then
    if [[ $(findmnt -rno SOURCE -M "$root") != "$name" ]]; then
      zfs mount "$name"
      changed "mounted $root"
    fi
    return 0
  fi
  if [[ ! -d $root ]]; then
    mkdir -p "$root"
    changed "$root/"
  fi
  ensure_fstab "$(disk_fstab_line "$device" "$fs" "$root")"
  ensure_mounted "$root" "$(readlink -f "$device")"
}
