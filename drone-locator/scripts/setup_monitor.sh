#!/usr/bin/env bash
# Put a Wi-Fi adapter into monitor (listen-only) mode on one channel.
# Usage: sudo scripts/setup_monitor.sh wlan1 [channel]
set -euo pipefail
IFACE=${1:?usage: setup_monitor.sh IFACE [CHANNEL]}
CH=${2:-6}
# Stop NetworkManager from managing (and re-configuring) this adapter.
if command -v nmcli >/dev/null; then nmcli device set "$IFACE" managed no || true; fi
ip link set "$IFACE" down
iw dev "$IFACE" set type monitor
ip link set "$IFACE" up
iw dev "$IFACE" set channel "$CH"
iw dev "$IFACE" info
