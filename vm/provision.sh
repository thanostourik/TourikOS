#!/usr/bin/env bash
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

# Bento's config for eth0, a name this box never has: every boot waited 2 minutes for it to come online.
rm -f /etc/netplan/01-netcfg.yaml

if ! dpkg -s xfsprogs zfsutils-linux unattended-upgrades >/dev/null 2>&1; then
  apt-get -o DPkg::Lock::Timeout=600 update
  apt-get -o DPkg::Lock::Timeout=600 install -y xfsprogs zfsutils-linux unattended-upgrades
fi
systemctl unmask apt-daily.service apt-daily-upgrade.service
systemctl enable apt-daily.timer apt-daily-upgrade.timer

blank_disks() {
  local disk
  for disk in $(lsblk -dnpo NAME,TYPE | awk '$2 == "disk" { print $1 }'); do
    [[ $(lsblk -n "$disk" | wc -l) -eq 1 ]] || continue
    blkid -p "$disk" >/dev/null 2>&1 && continue
    echo "$disk"
  done
}

mapfile -t disks < <(blank_disks)

next_disk() {
  if [[ ${#disks[@]} -eq 0 ]]; then
    echo "provision: no blank data disk left for $1" >&2
    exit 1
  fi
  disk=${disks[0]}
  disks=("${disks[@]:1}")
}

mount_in_fstab() {
  local fstype=$1 target=$2 uuid
  uuid=$(blkid -p -s UUID -o value "$disk")
  mkdir -p "$target"
  echo "UUID=$uuid $target $fstype defaults 0 2" >>/etc/fstab
  systemctl daemon-reload
  mount "$target"
}

if ! findmnt -n /bench/ext4 >/dev/null; then
  next_disk /bench/ext4
  mkfs.ext4 -q "$disk"
  mount_in_fstab ext4 /bench/ext4
fi

if ! findmnt -n /bench/xfs >/dev/null; then
  next_disk /bench/xfs
  mkfs.xfs -q -m reflink=1 "$disk"
  mount_in_fstab xfs /bench/xfs
fi

if ! zpool list bench >/dev/null 2>&1; then
  next_disk /bench/zfs
  by_path=$(find /dev/disk/by-path -lname "*/${disk##*/}")
  zpool create -m /bench/zfs bench "$by_path"
fi

chown vagrant:vagrant /bench/ext4 /bench/xfs /bench/zfs

mkdir -p /srv/mirrors
while read -r name _; do
  [[ -d /srv/mirrors/$name.git ]] && continue
  if [[ ! -d /vagrant/vm/mirrors/$name.git ]]; then
    echo "provision: mirror $name is missing, run vm/vm.sh mirrors on the host" >&2
    exit 1
  fi
  cp -a "/vagrant/vm/mirrors/$name.git" /srv/mirrors/
  chown -R vagrant:vagrant "/srv/mirrors/$name.git"
done </vagrant/vm/mirrors.tsv

while pgrep -x ext4lazyinit >/dev/null; do
  sleep 1
done
while systemctl show -p ActiveState --value apt-daily.service apt-daily-upgrade.service |
  grep -qxE 'active|activating|deactivating|reloading'; do
  sleep 5
done

lsblk -f
zpool status bench
du -sh /srv/mirrors/*
