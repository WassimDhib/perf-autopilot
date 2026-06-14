#!/usr/bin/env bash
# Collect OS and hardware information from a server.
# Usage:  collect-os.sh [ssh-target]
#   ssh-target: user@host  — omit or use "local" to run on current machine
# Output: JSON to stdout

set -euo pipefail
TARGET="${1:-local}"

run() {
    if [ "$TARGET" = "local" ]; then
        bash -c "$1" 2>/dev/null || true
    else
        ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 "$TARGET" "$1" 2>/dev/null || true
    fi
}

# ── OS ──────────────────────────────────────────────────────────────────────
OS_NAME=$(run 'cat /etc/os-release 2>/dev/null | grep "^NAME=" | cut -d= -f2 | tr -d "\""' || run 'uname -s')
OS_VERSION=$(run 'cat /etc/os-release 2>/dev/null | grep "^VERSION_ID=" | cut -d= -f2 | tr -d "\""' || run 'uname -r')
KERNEL=$(run 'uname -r')
HOSTNAME=$(run 'hostname -f 2>/dev/null || hostname')
IP=$(run 'hostname -I 2>/dev/null | awk "{print \$1}" || ifconfig 2>/dev/null | grep "inet " | grep -v 127.0.0.1 | head -1 | awk "{print \$2}"')
TIMEZONE=$(run 'timedatectl show --property=Timezone --value 2>/dev/null || date +%Z')
NTP=$(run 'timedatectl show --property=NTPSynchronized --value 2>/dev/null || echo unknown')

# ── CPU ─────────────────────────────────────────────────────────────────────
CPU_MODEL=$(run 'grep "model name" /proc/cpuinfo 2>/dev/null | head -1 | cut -d: -f2 | xargs || sysctl -n machdep.cpu.brand_string 2>/dev/null || echo unknown')
PHYSICAL_CORES=$(run 'grep -c "^processor" /proc/cpuinfo 2>/dev/null || sysctl -n hw.physicalcpu 2>/dev/null || echo 0')
LOGICAL_THREADS=$(run 'nproc 2>/dev/null || sysctl -n hw.logicalcpu 2>/dev/null || echo 0')
NUMA_NODES=$(run 'ls /sys/devices/system/node 2>/dev/null | grep -c "^node[0-9]" || echo 1')
CPU_MHZ=$(run 'grep "cpu MHz" /proc/cpuinfo 2>/dev/null | head -1 | cut -d: -f2 | xargs || echo unknown')

# ── Memory ──────────────────────────────────────────────────────────────────
RAM_KB=$(run 'grep MemTotal /proc/meminfo 2>/dev/null | awk "{print \$2}" || sysctl -n hw.memsize 2>/dev/null | awk "{print int(\$1/1024)}" || echo 0')
RAM_GB=$(awk "BEGIN {printf \"%.1f\", $RAM_KB/1024/1024}")
SWAP_KB=$(run 'grep SwapTotal /proc/meminfo 2>/dev/null | awk "{print \$2}" || echo 0')
SWAP_GB=$(awk "BEGIN {printf \"%.1f\", $SWAP_KB/1024/1024}")

# ── Limits ──────────────────────────────────────────────────────────────────
ULIMIT_FILES=$(run 'ulimit -n')
ULIMIT_PROCS=$(run 'ulimit -u')

# ── Transparent Huge Pages (important for DB/JVM perf) ──────────────────────
THP=$(run 'cat /sys/kernel/mm/transparent_hugepage/enabled 2>/dev/null || echo n/a')

# ── Disk ────────────────────────────────────────────────────────────────────
DISK_INFO=$(run 'df -h / 2>/dev/null | tail -1 | awk "{print \$2\" total, \"\$4\" avail\"}" || echo unknown')

cat <<EOF
{
  "hostname": "$(echo $HOSTNAME | sed 's/"/\\"/g')",
  "ip": "$(echo $IP | xargs)",
  "os": {
    "name": "$(echo $OS_NAME | sed 's/"/\\"/g')",
    "version": "$(echo $OS_VERSION | sed 's/"/\\"/g')",
    "kernel": "$(echo $KERNEL | sed 's/"/\\"/g')",
    "timezone": "$(echo $TIMEZONE | sed 's/"/\\"/g')",
    "ntp_synchronized": "$(echo $NTP | xargs)"
  },
  "cpu": {
    "model": "$(echo $CPU_MODEL | sed 's/"/\\"/g')",
    "physical_cores": $(echo $PHYSICAL_CORES | xargs),
    "logical_threads": $(echo $LOGICAL_THREADS | xargs),
    "numa_nodes": $(echo $NUMA_NODES | xargs),
    "mhz": "$(echo $CPU_MHZ | xargs)"
  },
  "memory": {
    "ram_gb": $RAM_GB,
    "swap_gb": $SWAP_GB
  },
  "limits": {
    "open_files": "$(echo $ULIMIT_FILES | xargs)",
    "max_processes": "$(echo $ULIMIT_PROCS | xargs)"
  },
  "kernel_params": {
    "transparent_huge_pages": "$(echo $THP | sed 's/\[//' | sed 's/\]//' | awk '{print $1}')"
  },
  "disk_root": "$(echo $DISK_INFO | sed 's/"/\\"/g')"
}
EOF
