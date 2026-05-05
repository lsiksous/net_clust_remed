#!/usr/bin/env python3
"""analyze_drift.py — Compare node audits and produce a drift report.

Usage: python3 analyze_drift.py <audit_dir> [--baseline <hostname>]

If no baseline is given, the majority value for each item wins.
Output: drift_report.json + drift_report.txt in the audit directory.
"""
import json, sys, os, argparse
from collections import Counter
from pathlib import Path


def load_audits(audit_dir: str) -> dict:
    audits = {}
    for f in sorted(Path(audit_dir).glob("*.json")):
        with open(f) as fh:
            data = json.load(fh)
            if "error" not in data:
                audits[data["hostname"]] = data
    return audits


def parse_packages(pkg_text: str) -> dict:
    """Return {name: version} from tab-separated package list."""
    pkgs = {}
    for line in pkg_text.strip().splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            pkgs[parts[0]] = parts[1]
    return pkgs


def majority_value(values: list):
    """Return the most common value."""
    if not values:
        return None
    return Counter(values).most_common(1)[0][0]


def diff_packages(audits: dict, baseline_host: str = None) -> dict:
    """Find package differences across nodes."""
    all_pkgs = {}
    for host, data in audits.items():
        all_pkgs[host] = parse_packages(data.get("packages", {}).get("list", ""))

    # Build union of all package names
    all_names = set()
    for pkgs in all_pkgs.values():
        all_names.update(pkgs.keys())

    diffs = {}
    for name in sorted(all_names):
        versions = {h: pkgs.get(name, "<missing>") for h, pkgs in all_pkgs.items()}
        unique = set(versions.values())
        if len(unique) > 1:
            if baseline_host and baseline_host in versions:
                expected = versions[baseline_host]
            else:
                expected = majority_value(list(versions.values()))
            drifted = {h: v for h, v in versions.items() if v != expected}
            if drifted:
                diffs[name] = {"expected": expected, "drifted": drifted}
    return diffs


def diff_scalar(audits: dict, extract_fn, label: str, baseline_host: str = None) -> dict:
    """Compare a scalar value across nodes."""
    values = {h: extract_fn(d) for h, d in audits.items()}
    unique = set(values.values())
    if len(unique) <= 1:
        return {}
    if baseline_host and baseline_host in values:
        expected = values[baseline_host]
    else:
        expected = majority_value(list(values.values()))
    drifted = {h: v for h, v in values.items() if v != expected}
    return {label: {"expected": expected, "drifted": drifted}} if drifted else {}


def diff_network(audits: dict, baseline_host: str = None) -> dict:
    results = {}
    results.update(diff_scalar(audits, lambda d: d.get("network", {}).get("dns", ""), "dns", baseline_host))
    results.update(diff_scalar(audits, lambda d: d.get("network", {}).get("netplan", ""), "netplan", baseline_host))
    results.update(diff_scalar(audits, lambda d: d.get("network", {}).get("resolved_conf", ""), "resolved_conf", baseline_host))
    results.update(diff_scalar(audits, lambda d: d.get("network", {}).get("network_interfaces", ""), "network_interfaces", baseline_host))
    results.update(diff_scalar(audits, lambda d: d.get("network", {}).get("ntp_conf", ""), "ntp_conf", baseline_host))
    results.update(diff_scalar(audits, lambda d: d.get("network", {}).get("hosts_file", ""), "hosts_file", baseline_host))
    return results


def diff_tools(audits: dict, baseline_host: str = None) -> dict:
    """Detect which expected tools are missing on which nodes."""
    results = {}
    results.update(diff_scalar(audits, lambda d: d.get("tools", {}).get("present", ""), "tools_present", baseline_host))
    results.update(diff_scalar(audits, lambda d: d.get("tools", {}).get("missing", ""), "tools_missing", baseline_host))
    return results
    return results


def diff_kernel(audits: dict, baseline_host: str = None) -> dict:
    results = {}
    results.update(diff_scalar(audits, lambda d: d.get("kernel", {}).get("version", ""), "kernel_version", baseline_host))
    # Compare sysctl keys that differ
    all_sysctls = {}
    for host, data in audits.items():
        kv = {}
        for line in data.get("kernel", {}).get("sysctl", "").splitlines():
            if "=" in line:
                k, _, v = line.partition("=")
                kv[k.strip()] = v.strip()
        all_sysctls[host] = kv

    all_keys = set()
    for kv in all_sysctls.values():
        all_keys.update(kv.keys())

    sysctl_diffs = {}
    for key in sorted(all_keys):
        vals = {h: kv.get(key, "<unset>") for h, kv in all_sysctls.items()}
        unique = set(vals.values())
        if len(unique) > 1:
            if baseline_host and baseline_host in vals:
                expected = vals[baseline_host]
            else:
                expected = majority_value(list(vals.values()))
            drifted = {h: v for h, v in vals.items() if v != expected}
            if drifted:
                sysctl_diffs[key] = {"expected": expected, "drifted": drifted}

    if sysctl_diffs:
        results["sysctl"] = sysctl_diffs
    return results


def diff_cloudera(audits: dict, baseline_host: str = None) -> dict:
    results = {}
    results.update(diff_scalar(audits, lambda d: d.get("cloudera", {}).get("parcels", ""), "parcels", baseline_host))
    results.update(diff_scalar(audits, lambda d: d.get("cloudera", {}).get("java_version", ""), "java_version", baseline_host))
    return results


def generate_text_report(report: dict) -> str:
    lines = ["=" * 60, "CDP CLUSTER DRIFT REPORT", "=" * 60, ""]
    for section, diffs in report.items():
        if not diffs:
            continue
        lines.append(f"--- {section.upper()} ---")
        if section == "packages":
            for pkg, info in diffs.items():
                lines.append(f"  {pkg}: expected={info['expected']}")
                for h, v in info["drifted"].items():
                    lines.append(f"    {h}: {v}")
        elif section == "kernel" and "sysctl" in diffs:
            for key in diffs:
                if key == "sysctl":
                    for sk, si in diffs["sysctl"].items():
                        lines.append(f"  sysctl {sk}: expected={si['expected']}")
                        for h, v in si["drifted"].items():
                            lines.append(f"    {h}: {v}")
                else:
                    lines.append(f"  {key}: expected={diffs[key]['expected']}")
                    for h, v in diffs[key]["drifted"].items():
                        lines.append(f"    {h}: {v}")
        else:
            for key, info in diffs.items():
                exp = info["expected"][:80] if isinstance(info["expected"], str) else info["expected"]
                lines.append(f"  {key}: expected={exp}...")
                for h, v in info["drifted"].items():
                    short = v[:80] if isinstance(v, str) else v
                    lines.append(f"    {h}: {short}...")
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Analyze CDP node drift")
    parser.add_argument("audit_dir", help="Directory containing node audit JSON files")
    parser.add_argument("--baseline", help="Hostname to use as the reference baseline", default=None)
    args = parser.parse_args()

    audits = load_audits(args.audit_dir)
    if len(audits) < 2:
        print(f"Need at least 2 valid audits, found {len(audits)}", file=sys.stderr)
        sys.exit(1)

    print(f"Analyzing {len(audits)} nodes: {', '.join(sorted(audits.keys()))}")

    report = {
        "meta": {"nodes": sorted(audits.keys()), "baseline": args.baseline or "majority"},
        "packages": diff_packages(audits, args.baseline),
        "network": diff_network(audits, args.baseline),
        "kernel": diff_kernel(audits, args.baseline),
        "cloudera": diff_cloudera(audits, args.baseline),
        "tools": diff_tools(audits, args.baseline),
    }

    # Count total drifts
    total = sum(len(v) for k, v in report.items() if k != "meta")
    print(f"Found {total} drift items")

    out_json = os.path.join(args.audit_dir, "drift_report.json")
    out_txt = os.path.join(args.audit_dir, "drift_report.txt")

    with open(out_json, "w") as f:
        json.dump(report, f, indent=2)
    with open(out_txt, "w") as f:
        f.write(generate_text_report(report))

    print(f"Reports written to:\n  {out_json}\n  {out_txt}")
    print(f"\nNext: python3 scripts/generate_playbooks.py {args.audit_dir}/drift_report.json")


if __name__ == "__main__":
    main()
