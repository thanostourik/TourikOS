#!/usr/bin/env bash
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

# Bento's config for eth0, a name this box never has: every boot waited 2 minutes for it to come online.
rm -f /etc/netplan/01-netcfg.yaml

if ! dpkg -s unattended-upgrades >/dev/null 2>&1; then
  apt-get -o DPkg::Lock::Timeout=600 update
  apt-get -o DPkg::Lock::Timeout=600 install -y unattended-upgrades
fi
systemctl unmask apt-daily.service apt-daily-upgrade.service
systemctl enable apt-daily.timer apt-daily-upgrade.timer

while systemctl show -p ActiveState --value apt-daily.service apt-daily-upgrade.service |
  grep -qxE 'active|activating|deactivating|reloading'; do
  sleep 5
done

lsblk -f
