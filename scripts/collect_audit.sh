#!/usr/bin/env bash
# collect_audit.sh — Run on each CDP node (via ssh/ansible) to snapshot its state.
# Output: JSON to stdout. Redirect to <hostname>.json on the controller.
set -euo pipefail

HOST=$(hostname -f 2>/dev/null || hostname)
TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)

# --- Network (file-based, no tool dependencies) ---
interfaces=$(ip -j addr show 2>/dev/null || cat /sys/class/net/*/address 2>/dev/null || echo "")
routes=$(ip -j route show 2>/dev/null || cat /proc/net/route 2>/dev/null || echo "")
dns=$(cat /etc/resolv.conf 2>/dev/null | grep -v '^#' | grep -v '^$')
netplan=$(cat /etc/netplan/*.yaml 2>/dev/null || echo "")
resolved_conf=$(cat /etc/systemd/resolved.conf 2>/dev/null || echo "")
ntp_conf=$(cat /etc/chrony/chrony.conf 2>/dev/null || cat /etc/systemd/timesyncd.conf 2>/dev/null || echo "")
hosts_file=$(cat /etc/hosts)
network_interfaces=$(cat /etc/network/interfaces 2>/dev/null || echo "")

# --- Expected tools inventory (detect what's missing) ---
expected_tools="resolvectl nmcli netstat ss ip chronyc timedatectl systemctl journalctl dpkg apt"
tools_present=""
tools_missing=""
for tool in $expected_tools; do
    if command -v "$tool" &>/dev/null; then
        tools_present="$tools_present $tool"
    else
        tools_missing="$tools_missing $tool"
    fi
done

# --- Packages (Ubuntu/dpkg) ---
packages=$(dpkg-query -W -f='${Package}\t${Version}\t${Status}\n' | sort)

# --- Kernel ---
kernel=$(uname -r)
sysctl_dump=$(sysctl -a 2>/dev/null | sort)

# --- CDP / Cloudera specific ---
cm_agent_conf=""
[ -f /etc/cloudera-scm-agent/config.ini ] && cm_agent_conf=$(cat /etc/cloudera-scm-agent/config.ini)
parcel_list=$(ls /opt/cloudera/parcels/ 2>/dev/null || echo "")
java_version=$(java -version 2>&1 | head -1 || echo "")
apt_sources=$(cat /etc/apt/sources.list 2>/dev/null; cat /etc/apt/sources.list.d/*.list 2>/dev/null || echo "")

# --- Users / Groups ---
local_users=$(awk -F: '$3>=1000{print $1":"$3":"$6}' /etc/passwd)

# --- Package history (for timeline/lineage) ---
dpkg_log=$(zcat /var/log/dpkg.log.*.gz 2>/dev/null; cat /var/log/dpkg.log.1 2>/dev/null; cat /var/log/dpkg.log 2>/dev/null)
apt_history=$(zcat /var/log/apt/history.log.*.gz 2>/dev/null; cat /var/log/apt/history.log.1 2>/dev/null; cat /var/log/apt/history.log 2>/dev/null)

# --- Config file modification timestamps ---
config_files="/etc/resolv.conf /etc/hosts /etc/systemd/resolved.conf /etc/chrony/chrony.conf /etc/systemd/timesyncd.conf /etc/network/interfaces /etc/cloudera-scm-agent/config.ini /etc/sysctl.conf /etc/apt/sources.list"
file_mtimes=""
for f in $config_files; do
    [ -f "$f" ] && file_mtimes="$file_mtimes$f	$(stat -c '%Y %y' "$f" 2>/dev/null)
"
done
# Also grab netplan files
for f in /etc/netplan/*.yaml; do
    [ -f "$f" ] && file_mtimes="$file_mtimes$f	$(stat -c '%Y %y' "$f" 2>/dev/null)
"
done
# apt sources.list.d
for f in /etc/apt/sources.list.d/*.list; do
    [ -f "$f" ] && file_mtimes="$file_mtimes$f	$(stat -c '%Y %y' "$f" 2>/dev/null)
"
done

# --- Emit JSON ---
python3 -c "
import json, sys
data = {
    'hostname': '''${HOST}''',
    'timestamp': '''${TS}''',
    'network': {
        'interfaces': '''${interfaces}''',
        'routes': '''${routes}''',
        'dns': '''${dns}''',
        'netplan': '''${netplan}''',
        'resolved_conf': '''${resolved_conf}''',
        'network_interfaces': '''${network_interfaces}''',
        'ntp_conf': '''${ntp_conf}''',
        'hosts_file': '''${hosts_file}'''
    },
    'packages': {
        'manager': 'dpkg',
        'list': '''${packages}'''
    },
    'kernel': {
        'version': '''${kernel}''',
        'sysctl': '''${sysctl_dump}'''
    },
    'cloudera': {
        'cm_agent_conf': '''${cm_agent_conf}''',
        'parcels': '''${parcel_list}''',
        'java_version': '''${java_version}'''
    },
    'tools': {
        'present': '''${tools_present}'''.strip(),
        'missing': '''${tools_missing}'''.strip()
    },
    'history': {
        'dpkg_log': '''${dpkg_log}''',
        'apt_history': '''${apt_history}''',
        'file_mtimes': '''${file_mtimes}'''
    },
    'users': '''${local_users}'''
}
json.dump(data, sys.stdout, indent=2)
"
