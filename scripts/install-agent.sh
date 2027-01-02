#!/bin/sh
# Optional system services for a dedicated Ubuntu installation.
set -eu
cd "$(dirname "$0")/.."
here=$(pwd -P)
if [ "$(id -u)" != 0 ]; then
    echo "Run as root in the deployment checkout." >&2
    exit 1
fi
case "$here" in
  *[!a-zA-Z0-9_./-]*) echo "Use a simple absolute path without spaces." >&2; exit 1 ;;
esac
for item in "$here" "$here/.git" "$here/scripts" "$here/scripts/host_agent.py" "$here/scripts/monitor.py" "$here/compose.yaml" "$here/deploy" "$here/deploy/compose.host.yaml" "$here/deploy/compose.legacy.yaml"; do
    if [ "$(stat -c %u "$item")" != 0 ] || [ -L "$item" ] || [ -n "$(find "$item" -maxdepth 0 -perm /022 -print)" ]; then
        echo "Expected root-owned deployment files, writable only by root." >&2
        exit 1
    fi
done
if [ -L .local ] || { [ -d .local ] && [ -n "$(find .local \( -type l -o ! -user root \) -print -quit)" ]; }; then
    echo "Use a dedicated local directory owned by root without symbolic links." >&2
    exit 1
fi
for name in secretary-host secretary-monitor; do
    if [ -e "/etc/systemd/system/$name.service" ]; then
        echo "Service $name already exists. Check the installation." >&2
        exit 1
    fi
done
if [ ! -e .local/operations/current.json ]; then
    python3 -I scripts/host_agent.py --init
fi
for name in secretary-host secretary-monitor; do
    cmd="host_agent.py"
    if [ "$name" = secretary-monitor ]; then cmd="monitor.py --server"; fi
    cat >"/etc/systemd/system/$name.service" <<EOF
[Unit]
Description=Secretary $name
After=docker.service network-online.target
Requires=docker.service

[Service]
WorkingDirectory=$here
ExecStart=/usr/bin/python3 -I $here/scripts/$cmd
Restart=always
RestartSec=8
UMask=0022
PrivateTmp=true
NoNewPrivileges=true
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
EOF
done
systemctl daemon-reload
systemctl enable --now secretary-host.service secretary-monitor.service
