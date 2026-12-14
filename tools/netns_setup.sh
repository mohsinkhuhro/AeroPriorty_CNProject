#!/usr/bin/env bash
# Create the two-namespace TUN topology used by tools/netemu.py.
#   aps (drone / sender)   10.77.0.1  --tuns ==[netemu]== tunr--  10.77.0.2  apr (ground station)
# Usage: sudo tools/netns_setup.sh up|down [slow_start_after_idle(0|1)]
set -euo pipefail
ACTION=${1:-up}
SSAI=${2:-1}
CC=${CC:-cubic}   # congestion control used by both endpoints (CUBIC = Linux/Android/Windows default)
if [[ "$ACTION" == "down" ]]; then
  ip netns del aps 2>/dev/null || true
  ip netns del apr 2>/dev/null || true
  exit 0
fi
ip netns del aps 2>/dev/null || true
ip netns del apr 2>/dev/null || true
ip netns add aps
ip netns add apr
# child namespaces may only select algorithms in the init namespace's allowed list
sysctl -q -w net.ipv4.tcp_allowed_congestion_control="$(sysctl -n net.ipv4.tcp_available_congestion_control)" || true
for ns in aps apr; do
  ip netns exec $ns ip link set lo up
  ip netns exec $ns sysctl -q -w net.ipv4.tcp_congestion_control="$CC"
  # Linux defaults are kept (CUBIC, SACK, timestamps, initcwnd 10); only idle restart is configurable.
  ip netns exec $ns sysctl -q -w net.ipv4.tcp_slow_start_after_idle="$SSAI"
  ip netns exec $ns sysctl -q -w net.ipv4.tcp_no_metrics_save=1
done
ip netns exec aps ip tuntap add dev tuns mode tun
ip netns exec apr ip tuntap add dev tunr mode tun
ip netns exec aps ip addr add 10.77.0.1/32 peer 10.77.0.2/32 dev tuns
ip netns exec apr ip addr add 10.77.0.2/32 peer 10.77.0.1/32 dev tunr
ip netns exec aps ip link set tuns mtu 1500 up
ip netns exec apr ip link set tunr mtu 1500 up
echo "namespaces aps/apr ready (cc=$(ip netns exec aps sysctl -n net.ipv4.tcp_congestion_control), tcp_slow_start_after_idle=$SSAI)"
