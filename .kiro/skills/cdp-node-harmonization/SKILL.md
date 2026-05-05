---
name: cdp-node-harmonization
description: Audit Ubuntu-based CDP cluster nodes for configuration drift and generate Ansible remediation playbooks. Use when working on cluster convergence, node provisioning, or drift analysis.
---

# CDP Node Harmonization Skill

## Workflow

Three-phase pipeline: **Collect → Analyze → Remediate**

An additional **Timeline** step reconstructs the chronology of changes.

### Phase 1 — Audit Collection

```
./scripts/run_audit.sh inventory/hosts.ini [ssh_user] [ssh_key]
```

- Pushes `collect_audit.sh` to each node via SSH
- Collects: network config, packages (dpkg), kernel params, sysctl, Cloudera agent config, parcels, Java version, apt sources, local users
- Output: `audits/<timestamp>/<hostname>.json` per node

### Phase 2 — Drift Analysis

```
python3 scripts/analyze_drift.py audits/<timestamp>/ [--baseline <hostname>]
```

- Compares all node audits; majority value wins unless `--baseline` is specified
- Detects drift in: packages, DNS, NTP, /etc/hosts, firewall, kernel version, sysctl, parcels, Java
- Output: `drift_report.json` + `drift_report.txt` in the audit directory

### Phase 3 — Playbook Generation

```
python3 scripts/generate_playbooks.py audits/<timestamp>/drift_report.json [--output-dir playbooks/]
```

- Reads drift report and generates idempotent Ansible roles:
  - `roles/network/` — DNS, NTP, /etc/hosts convergence
  - `roles/packages/` — Package version pinning (apt)
  - `roles/kernel/` — sysctl parameter enforcement
  - `roles/cloudera/` — Java version, parcel verification
- Master playbook: `playbooks/site.yml`

### Phase 3b — Timeline / Lineage

```
python3 scripts/timeline.py audits/<timestamp>/ [--since YYYY-MM-DD] [--packages pkg1,pkg2,...]
```

- Parses `/var/log/dpkg.log*` and `/var/log/apt/history.log*` from each node audit
- Reconstructs chronological order of all package install/upgrade/remove events
- Cross-references nodes to detect:
  - **partial_rollout**: a change applied to some nodes but not others
  - **version_mismatch**: all nodes changed but ended on different versions
- Output: `timeline_report.json` + `timeline_report.txt` in the audit directory

### Running Remediation

```
# Dry run first
ansible-playbook -i inventory/hosts.ini playbooks/site.yml --check --diff

# Apply
ansible-playbook -i inventory/hosts.ini playbooks/site.yml
```

## Project Layout

```
net_clust_remed/
├── inventory/hosts.ini          # Node inventory (edit with real hosts)
├── scripts/
│   ├── collect_audit.sh         # Runs on each node, emits JSON
│   ├── run_audit.sh             # Orchestrates collection across nodes
│   ├── analyze_drift.py         # Compares audits, finds drift
│   ├── timeline.py              # Reconstructs chronology of changes
│   └── generate_playbooks.py    # Drift report → Ansible roles
├── audits/                      # Timestamped audit snapshots
└── playbooks/                   # Generated Ansible playbooks
    ├── site.yml
    └── roles/{network,packages,kernel,cloudera}/
```

## Key Decisions

- **Baseline selection**: majority-wins by default, or pin to a known-good node with `--baseline`
- **Idempotent**: generated playbooks are safe to re-run; they converge to baseline state
- **CDP-aware**: collects Cloudera Manager agent config, parcel versions, Java version
- **Ubuntu-only**: targets dpkg/apt, Ubuntu NTP paths (/etc/chrony/chrony.conf), ufw firewall, openjdk-8-jdk
