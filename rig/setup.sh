#!/usr/bin/env bash
set -euo pipefail

NODES=(
  "20.20.2 df770b2a6f130ed8627c9782c988fda9669fa23898329a61a871e32f965e007d"
  "22.23.4 1805bcd35e6815559bd2eb97db438d3fdb0eb3a5e6a977b7c1badca76337e9ce"
  "24.22.2 48cc0e21e048790e54c0cf5749c2725005313d652651c40b7a21feb9697aaf75"
)
PACKAGE_MANAGERS=(pnpm@11.26.0 pnpm@12.4.1 yarn@4.3.1 pnpm@10.34.9)
POSTGRES_IMAGE=postgres:12.15-alpine3.18
APT_PACKAGES=(
  openjdk-21-jdk-headless docker.io postgresql-client eatmydata xvfb xauth
  libgtk-3-0t64 libnss3 libasound2t64 libgbm1 libxss1 libxtst6 google-chrome-stable
)
export COREPACK_HOME=/opt/corepack
export COREPACK_ENABLE_DOWNLOAD_PROMPT=0

[[ $(id -u) -eq 0 ]] || { echo "run as root: sudo $0" >&2; exit 1; }
RIG_USER=${SUDO_USER:-}
[[ -n $RIG_USER && $RIG_USER != root ]] || { echo "run with sudo as the user who runs the rig" >&2; exit 1; }

chrome_sources=/etc/apt/sources.list.d/google-chrome.sources
if [[ ! -f $chrome_sources ]]; then
  key=$(curl -fsSL https://dl.google.com/linux/linux_signing_key.pub)
  cat >"$chrome_sources" <<SOURCES
Types: deb
URIs: https://dl.google.com/linux/chrome-stable/deb/
Suites: stable
Components: main
Architectures: amd64
Signed-By:
$(sed -e 's/^$/./' -e 's/^/ /' <<<"$key")
SOURCES
fi
apt-get -o DPkg::Lock::Timeout=600 update -q
DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 install -y -q "${APT_PACKAGES[@]}"

for entry in "${NODES[@]}"; do
  read -r version sha <<<"$entry"
  dir=/opt/node-${version%%.*}
  if [[ $("$dir/bin/node" --version 2>/dev/null) != "v$version" ]]; then
    tarball=/tmp/node-v$version-linux-x64.tar.xz
    curl -fsSL -o "$tarball" "https://nodejs.org/dist/v$version/node-v$version-linux-x64.tar.xz"
    echo "$sha  $tarball" | sha256sum -c -
    rm -rf "$dir"
    mkdir -p "$dir"
    tar -xJf "$tarball" -C "$dir" --strip-components=1 --no-same-owner
    rm "$tarball"
  fi
  "$dir/bin/node" "$dir/bin/corepack" enable --install-directory "$dir/bin" pnpm yarn
done

mkdir -p "$COREPACK_HOME"
for manager in "${PACKAGE_MANAGERS[@]}"; do
  /opt/node-24/bin/node /opt/node-24/bin/corepack install -g "$manager"
done
chown -R "$RIG_USER:$(id -gn "$RIG_USER")" "$COREPACK_HOME"

usermod -aG docker "$RIG_USER"
docker pull -q "$POSTGRES_IMAGE"
loginctl enable-linger "$RIG_USER"

/opt/node-24/bin/node --version
java -version 2>&1 | head -1
/opt/google/chrome/chrome --version
docker image inspect --format '{{index .RepoDigests 0}}' "$POSTGRES_IMAGE"
df -h /
