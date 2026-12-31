#!/usr/bin/env bash
set -euo pipefail
root="$HOME/.local/share/sawstream"
mkdir -p "$root"
log="$root/setup.log"
if ! command -v python3 >/dev/null || ! python3 -I -c 'import ensurepip,venv,sys;sys.exit(sys.version_info<(3,10))' 2>/dev/null; then
    sudo_cmd=''
    if [ "$(id -u)" != 0 ]; then sudo_cmd=sudo; fi
    if command -v apt-get >/dev/null; then
        $sudo_cmd apt-get update
        $sudo_cmd apt-get install -y python3 python3-venv
    elif command -v dnf >/dev/null; then
        $sudo_cmd dnf install -y python3 python3-pip
    elif command -v pacman >/dev/null; then
        $sudo_cmd pacman -S --needed python
    fi
fi
echo "Setup log: $log"
script=$(mktemp)
trap 'rm -f "$script"' EXIT
curl -fsSL --retry 3 https://raw.githubusercontent.com/5ivesaw/SawStream/main/install.py -o "$script"
if ! python3 -I -u "$script" --repair 2>&1 | tee "$log"; then
    tail -n 25 "$log" >&2
    exit 1
fi
"$root/venv/bin/python" -I -m sawstream
