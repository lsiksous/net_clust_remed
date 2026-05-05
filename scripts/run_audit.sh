#!/usr/bin/env bash
# run_audit.sh — Push collect_audit.sh to all nodes and gather results.
# Usage: ./run_audit.sh <inventory_file> [ssh_user] [ssh_key]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
AUDIT_SCRIPT="${SCRIPT_DIR}/collect_audit.sh"
INVENTORY="${1:?Usage: $0 <inventory_file> [ssh_user] [ssh_key]}"
SSH_USER="${2:-root}"
SSH_KEY="${3:-}"
OUTPUT_DIR="${SCRIPT_DIR}/../audits/$(date +%Y%m%d_%H%M%S)"

mkdir -p "$OUTPUT_DIR"

SSH_OPTS="-o StrictHostKeyChecking=no -o ConnectTimeout=10"
[ -n "$SSH_KEY" ] && SSH_OPTS="$SSH_OPTS -i $SSH_KEY"

# Parse hosts from INI inventory (skip groups, comments, vars)
hosts=$(grep -v '^\[' "$INVENTORY" | grep -v '^#' | grep -v '^$' | grep -v '=' | awk '{print $1}')

echo "=== CDP Node Audit Collection ==="
echo "Output: $OUTPUT_DIR"
echo ""

for host in $hosts; do
    echo -n "Collecting from ${host}... "
    if scp $SSH_OPTS "$AUDIT_SCRIPT" "${SSH_USER}@${host}:/tmp/collect_audit.sh" &>/dev/null && \
       ssh $SSH_OPTS "${SSH_USER}@${host}" "bash /tmp/collect_audit.sh" > "${OUTPUT_DIR}/${host}.json" 2>/dev/null; then
        echo "OK"
    else
        echo "FAILED"
        echo "{\"hostname\": \"${host}\", \"error\": \"collection failed\"}" > "${OUTPUT_DIR}/${host}.json"
    fi
done

echo ""
echo "Collected $(ls "$OUTPUT_DIR"/*.json | wc -l | tr -d ' ') audits in $OUTPUT_DIR"
echo "Run: python3 scripts/analyze_drift.py $OUTPUT_DIR"
