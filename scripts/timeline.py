#!/usr/bin/env python3
"""timeline.py — Reconstruct the chronology of package changes across CDP nodes.

Usage: python3 timeline.py <audit_dir> [--since YYYY-MM-DD] [--packages pkg1,pkg2,...]

Parses dpkg.log history from each node audit and produces:
  - timeline_report.txt  : human-readable chronological view
  - timeline_report.json : machine-readable events

Cross-references nodes to show when and where divergence started.
"""
import json, sys, os, re, argparse
from collections import defaultdict
from datetime import datetime
from pathlib import Path


# dpkg.log line: "2026-03-15 10:42:07 install libssl3:amd64 <none> 3.0.2-0ubuntu1.15"
DPKG_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+"
    r"(install|upgrade|remove|purge|configure|trigproc|status)\s+"
    r"(\S+)\s+"
    r"(\S+)\s+"
    r"(\S+)$"
)

# Only track actual state changes
ACTIONS = {"install", "upgrade", "remove", "purge"}


def load_audits(audit_dir: str) -> dict:
    audits = {}
    for f in sorted(Path(audit_dir).glob("*.json")):
        with open(f) as fh:
            data = json.load(fh)
            if "error" not in data:
                audits[data["hostname"]] = data
    return audits


def parse_dpkg_log(log_text: str) -> list:
    """Parse dpkg log lines into structured events."""
    events = []
    for line in log_text.splitlines():
        m = DPKG_RE.match(line.strip())
        if m and m.group(2) in ACTIONS:
            ts, action, pkg, old_ver, new_ver = m.groups()
            # Strip :amd64 etc from package name
            pkg = pkg.split(":")[0]
            events.append({
                "timestamp": ts,
                "action": action,
                "package": pkg,
                "old_version": old_ver,
                "new_version": new_ver,
            })
    return events


def parse_file_mtimes(mtime_text: str) -> list:
    """Parse file mtime lines into events: '/etc/hosts\\t1714500000 2026-04-30 12:00:00...'"""
    events = []
    for line in mtime_text.strip().splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1].strip():
            filepath = parts[0]
            # Format: "epoch human_readable_date"
            ts_parts = parts[1].strip().split(" ", 1)
            if len(ts_parts) >= 2:
                # Use the human-readable part, trim to second precision
                human_ts = ts_parts[1][:19]  # "YYYY-MM-DD HH:MM:SS"
                events.append({
                    "timestamp": human_ts,
                    "action": "config_modified",
                    "package": filepath,
                    "old_version": "-",
                    "new_version": "-",
                })
    return events


def build_timeline(audits: dict, since: str = None, filter_pkgs: set = None) -> dict:
    """Build a unified timeline of all events across nodes."""
    # Per-node events
    node_events = {}
    for host, data in audits.items():
        log = data.get("history", {}).get("dpkg_log", "")
        events = parse_dpkg_log(log)
        # Add config file modification timestamps
        mtimes = data.get("history", {}).get("file_mtimes", "")
        events.extend(parse_file_mtimes(mtimes))
        if since:
            events = [e for e in events if e["timestamp"] >= since]
        if filter_pkgs:
            events = [e for e in events if e["package"] in filter_pkgs]
        events.sort(key=lambda e: e["timestamp"])
        node_events[host] = events

    # Unified timeline (all nodes merged)
    unified = []
    for host, events in node_events.items():
        for e in events:
            unified.append({**e, "host": host})
    unified.sort(key=lambda e: (e["timestamp"], e["host"]))

    # Divergence detection: find packages where nodes changed at different times
    # Build {package: {host: [(ts, action, version), ...]}}
    pkg_history = defaultdict(lambda: defaultdict(list))
    for host, events in node_events.items():
        for e in events:
            pkg_history[e["package"]][host].append(
                (e["timestamp"], e["action"], e["new_version"])
            )

    divergences = []
    hosts = sorted(audits.keys())
    for pkg, per_host in pkg_history.items():
        # Find packages that were changed on some nodes but not others,
        # or changed to different versions
        touched = set(per_host.keys())
        untouched = set(hosts) - touched
        if untouched:
            # Some nodes never got this change
            first_change = min(
                ev[0] for evs in per_host.values() for ev in evs
            )
            divergences.append({
                "package": pkg,
                "first_seen": first_change,
                "changed_on": sorted(touched),
                "missing_on": sorted(untouched),
                "type": "partial_rollout",
            })
        elif len(touched) > 1:
            # All nodes touched, but check if versions differ
            final_versions = {}
            for h, evs in per_host.items():
                final_versions[h] = evs[-1][2]  # last version
            if len(set(final_versions.values())) > 1:
                first_change = min(
                    ev[0] for evs in per_host.values() for ev in evs
                )
                divergences.append({
                    "package": pkg,
                    "first_seen": first_change,
                    "versions": final_versions,
                    "type": "version_mismatch",
                })

    divergences.sort(key=lambda d: d["first_seen"])

    # Config file mtime divergences: same file modified at different times across nodes
    config_mtimes = defaultdict(dict)  # {filepath: {host: timestamp}}
    for host, data in audits.items():
        for ev in parse_file_mtimes(data.get("history", {}).get("file_mtimes", "")):
            config_mtimes[ev["package"]][host] = ev["timestamp"]

    config_divergences = []
    for filepath, per_host in sorted(config_mtimes.items()):
        if len(set(per_host.values())) > 1:
            config_divergences.append({
                "file": filepath,
                "timestamps": per_host,
                "earliest": min(per_host.values()),
                "latest": max(per_host.values()),
            })
    config_divergences.sort(key=lambda d: d["latest"], reverse=True)

    return {
        "node_events": {h: evs for h, evs in node_events.items()},
        "unified_timeline": unified,
        "divergences": divergences,
        "config_divergences": config_divergences,
        "stats": {
            "total_events": len(unified),
            "nodes": len(node_events),
            "divergent_packages": len(divergences),
            "divergent_configs": len(config_divergences),
        },
    }


def format_text_report(timeline: dict) -> str:
    lines = ["=" * 70, "CHRONOLOGIE DE LA DÉRIVE — CLUSTERS CDP (CA-GIP)", "=" * 70, ""]

    stats = timeline["stats"]
    lines.append(f"Nœuds analysés : {stats['nodes']}")
    lines.append(f"Événements totaux : {stats['total_events']}")
    lines.append(f"Packages divergents : {stats['divergent_packages']}")
    lines.append(f"Fichiers config divergents : {stats['divergent_configs']}")
    lines.append("")

    # Config file divergences
    lines.append("-" * 70)
    lines.append("FICHIERS DE CONFIGURATION MODIFIÉS À DES DATES DIFFÉRENTES")
    lines.append("-" * 70)
    for d in timeline["config_divergences"]:
        lines.append(f"\n  {d['file']}  (écart: {d['earliest']} → {d['latest']})")
        for h, ts in sorted(d["timestamps"].items()):
            lines.append(f"    {h}: {ts}")

    # Divergences summary
    lines.append("-" * 70)
    lines.append("DIVERGENCES DÉTECTÉES (ordre chronologique)")
    lines.append("-" * 70)
    for d in timeline["divergences"]:
        lines.append(f"\n  [{d['first_seen']}] {d['package']} — {d['type']}")
        if d["type"] == "partial_rollout":
            lines.append(f"    Modifié sur : {', '.join(d['changed_on'])}")
            lines.append(f"    Absent sur  : {', '.join(d['missing_on'])}")
        elif d["type"] == "version_mismatch":
            for h, v in d["versions"].items():
                lines.append(f"    {h}: {v}")

    # Per-node recent activity
    lines.append("")
    lines.append("-" * 70)
    lines.append("ACTIVITÉ RÉCENTE PAR NŒUD (20 derniers événements)")
    lines.append("-" * 70)
    for host, events in sorted(timeline["node_events"].items()):
        lines.append(f"\n  --- {host} ({len(events)} événements) ---")
        for e in events[-20:]:
            lines.append(f"    {e['timestamp']}  {e['action']:8s}  {e['package']}  {e['old_version']} → {e['new_version']}")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Reconstruct package change timeline")
    parser.add_argument("audit_dir", help="Directory containing node audit JSON files")
    parser.add_argument("--since", help="Only show events after this date (YYYY-MM-DD)", default=None)
    parser.add_argument("--packages", help="Comma-separated list of packages to filter", default=None)
    args = parser.parse_args()

    audits = load_audits(args.audit_dir)
    if not audits:
        print("No valid audits found", file=sys.stderr)
        sys.exit(1)

    filter_pkgs = set(args.packages.split(",")) if args.packages else None
    timeline = build_timeline(audits, since=args.since, filter_pkgs=filter_pkgs)

    print(f"Parsed {timeline['stats']['total_events']} events across {timeline['stats']['nodes']} nodes")
    print(f"Found {timeline['stats']['divergent_packages']} divergent packages, {timeline['stats']['divergent_configs']} divergent config files")

    out_json = os.path.join(args.audit_dir, "timeline_report.json")
    out_txt = os.path.join(args.audit_dir, "timeline_report.txt")

    with open(out_json, "w") as f:
        json.dump(timeline, f, indent=2, default=str)
    with open(out_txt, "w") as f:
        f.write(format_text_report(timeline))

    print(f"\nReports:\n  {out_txt}\n  {out_json}")


if __name__ == "__main__":
    main()
