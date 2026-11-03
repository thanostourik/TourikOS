#!/usr/bin/env bash
set -euo pipefail
url=$1
shift
step() {
  local name=$1 start end
  shift
  start=$EPOCHREALTIME
  "$@" 2>&1 | tee "$name.txt"
  end=$EPOCHREALTIME
  echo "rig-browser $name $((${end//[.,]/} - ${start//[.,]/}))"
}
step open "$@" open "$url"
step snapshot "$@" snapshot
step screenshot "$@" screenshot
step reload "$@" reload
step snapshot-2 "$@" snapshot
step close "$@" close
