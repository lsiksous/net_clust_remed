#!/usr/bin/env python3
"""generate_playbooks.py — Turn a drift report into idempotent Ansible playbooks.

Usage: python3 generate_playbooks.py <drift_report.json> [--output-dir playbooks/]

Generates:
  - playbooks/site.yml           (master playbook)
  - playbooks/roles/packages/    (package convergence)
  - playbooks/roles/network/     (DNS, NTP, hosts, firewall)
  - playbooks/roles/kernel/      (sysctl tuning)
  - playbooks/roles/cloudera/    (parcels, java)
"""
import json, sys, os, argparse
from pathlib import Path

YAML_HEADER = "---\n"


def ensure_dir(path: str):
    Path(path).mkdir(parents=True, exist_ok=True)


def write_yaml(path: str, content: str):
    with open(path, "w") as f:
        f.write(content)
    print(f"  wrote {path}")


def gen_packages_role(pkg_diffs: dict, out: str):
    """Generate a role that ensures correct package versions."""
    ensure_dir(f"{out}/roles/packages/tasks")
    ensure_dir(f"{out}/roles/packages/defaults")

    # Build package list for defaults
    pkg_list = []
    for name, info in pkg_diffs.items():
        if info["expected"] != "<missing>":
            pkg_list.append({"name": name, "version": info["expected"]})

    absent_list = [name for name, info in pkg_diffs.items() if info["expected"] == "<missing>"]

    defaults = YAML_HEADER + f"# Auto-generated from drift report\ncdp_packages_present:\n"
    for p in pkg_list:
        defaults += f"  - name: \"{p['name']}\"\n    version: \"{p['version']}\"\n"
    defaults += f"\ncdp_packages_absent:\n"
    for name in absent_list:
        defaults += f"  - \"{name}\"\n"

    tasks = YAML_HEADER + """# Converge packages to baseline (Ubuntu/apt)
- name: Install/update packages to expected versions
  ansible.builtin.apt:
    name: "{{ item.name }}={{ item.version }}"
    state: present
    update_cache: true
  loop: "{{ cdp_packages_present }}"

- name: Remove unexpected packages
  ansible.builtin.apt:
    name: "{{ item }}"
    state: absent
  loop: "{{ cdp_packages_absent }}"
"""
    write_yaml(f"{out}/roles/packages/defaults/main.yml", defaults)
    write_yaml(f"{out}/roles/packages/tasks/main.yml", tasks)


def gen_network_role(net_diffs: dict, out: str):
    """Generate network convergence role."""
    ensure_dir(f"{out}/roles/network/tasks")
    ensure_dir(f"{out}/roles/network/templates")
    ensure_dir(f"{out}/roles/network/defaults")

    defaults = YAML_HEADER + "# Auto-generated from drift report\n"
    tasks = YAML_HEADER

    if "dns" in net_diffs:
        defaults += f"cdp_resolv_conf: |\n"
        for line in net_diffs["dns"]["expected"].splitlines():
            defaults += f"  {line}\n"
        tasks += """
- name: Converge /etc/resolv.conf
  ansible.builtin.copy:
    content: "{{ cdp_resolv_conf }}"
    dest: /etc/resolv.conf
    owner: root
    mode: '0644'
"""

    if "ntp_conf" in net_diffs:
        defaults += f"\ncdp_ntp_conf: |\n"
        for line in net_diffs["ntp_conf"]["expected"].splitlines():
            defaults += f"  {line}\n"
        tasks += """
- name: Converge NTP/chrony configuration
  ansible.builtin.copy:
    content: "{{ cdp_ntp_conf }}"
    dest: /etc/chrony/chrony.conf
    owner: root
    mode: '0644'
  notify: restart chronyd
"""

    if "hosts_file" in net_diffs:
        defaults += f"\ncdp_hosts_file: |\n"
        for line in net_diffs["hosts_file"]["expected"].splitlines():
            defaults += f"  {line}\n"
        tasks += """
- name: Converge /etc/hosts
  ansible.builtin.copy:
    content: "{{ cdp_hosts_file }}"
    dest: /etc/hosts
    owner: root
    mode: '0644'
"""

    write_yaml(f"{out}/roles/network/defaults/main.yml", defaults)
    write_yaml(f"{out}/roles/network/tasks/main.yml", tasks)

    # Handlers
    ensure_dir(f"{out}/roles/network/handlers")
    handlers = YAML_HEADER + """
- name: restart chronyd
  ansible.builtin.service:
    name: chronyd
    state: restarted
"""
    write_yaml(f"{out}/roles/network/handlers/main.yml", handlers)


def gen_kernel_role(kernel_diffs: dict, out: str):
    """Generate sysctl convergence role."""
    ensure_dir(f"{out}/roles/kernel/tasks")
    ensure_dir(f"{out}/roles/kernel/defaults")

    sysctl_items = kernel_diffs.get("sysctl", {})
    defaults = YAML_HEADER + "# Auto-generated sysctl baseline\ncdp_sysctl_params:\n"
    for key, info in sysctl_items.items():
        defaults += f"  \"{key}\": \"{info['expected']}\"\n"

    tasks = YAML_HEADER + """
- name: Apply sysctl parameters
  ansible.posix.sysctl:
    name: "{{ item.key }}"
    value: "{{ item.value }}"
    sysctl_set: true
    state: present
    reload: true
  loop: "{{ cdp_sysctl_params | dict2items }}"
"""
    write_yaml(f"{out}/roles/kernel/defaults/main.yml", defaults)
    write_yaml(f"{out}/roles/kernel/tasks/main.yml", tasks)


def gen_cloudera_role(cdp_diffs: dict, out: str):
    """Generate Cloudera-specific convergence role."""
    ensure_dir(f"{out}/roles/cloudera/tasks")
    ensure_dir(f"{out}/roles/cloudera/defaults")

    defaults = YAML_HEADER + "# Auto-generated Cloudera baseline\n"
    tasks = YAML_HEADER

    if "java_version" in cdp_diffs:
        defaults += f"cdp_java_version: \"{cdp_diffs['java_version']['expected']}\"\n"
        tasks += """
- name: Ensure correct Java version
  ansible.builtin.apt:
    name: "openjdk-8-jdk"
    state: present
    update_cache: true
"""

    if "parcels" in cdp_diffs:
        defaults += f"\ncdp_expected_parcels: \"{cdp_diffs['parcels']['expected']}\"\n"
        tasks += """
- name: Verify Cloudera parcels
  ansible.builtin.debug:
    msg: "Parcel drift detected — manual review recommended. Expected: {{ cdp_expected_parcels }}"
"""

    write_yaml(f"{out}/roles/cloudera/defaults/main.yml", defaults)
    write_yaml(f"{out}/roles/cloudera/tasks/main.yml", tasks)


def gen_tools_role(tools_diffs: dict, out: str):
    """Generate role to install missing expected tools."""
    ensure_dir(f"{out}/roles/tools/tasks")
    ensure_dir(f"{out}/roles/tools/defaults")

    # Map tool commands to their Ubuntu packages
    tool_to_pkg = {
        "resolvectl": "systemd-resolved",
        "nmcli": "network-manager",
        "netstat": "net-tools",
        "ss": "iproute2",
        "ip": "iproute2",
        "chronyc": "chrony",
        "timedatectl": "systemd-timesyncd",
        "systemctl": "systemd",
        "journalctl": "systemd",
        "dpkg": "dpkg",
        "apt": "apt",
    }

    # Collect all tools that are missing on any node
    missing_tools = set()
    if "tools_missing" in tools_diffs:
        for host, val in tools_diffs["tools_missing"].get("drifted", {}).items():
            missing_tools.update(val.split())
        # Also check expected value — if baseline has missing tools too
        expected = tools_diffs["tools_missing"].get("expected", "")
        if expected:
            missing_tools.update(expected.split())

    pkgs = sorted({tool_to_pkg[t] for t in missing_tools if t in tool_to_pkg})

    defaults = YAML_HEADER + "# Expected tools and their packages\ncdp_required_tool_packages:\n"
    for p in pkgs:
        defaults += f"  - \"{p}\"\n"

    tasks = YAML_HEADER + """# Ensure expected system tools are installed
- name: Install required system tools
  ansible.builtin.apt:
    name: "{{ cdp_required_tool_packages }}"
    state: present
    update_cache: true
"""
    write_yaml(f"{out}/roles/tools/defaults/main.yml", defaults)
    write_yaml(f"{out}/roles/tools/tasks/main.yml", tasks)


def gen_site_playbook(out: str):
    site = YAML_HEADER + """# CDP Node Harmonization — Master Playbook
# Run: ansible-playbook -i inventory/hosts.ini playbooks/site.yml
- name: Converge CDP cluster nodes
  hosts: cdp_all
  become: true
  roles:
    - tools
    - network
    - packages
    - kernel
    - cloudera
"""
    write_yaml(f"{out}/site.yml", site)


def main():
    parser = argparse.ArgumentParser(description="Generate Ansible playbooks from drift report")
    parser.add_argument("drift_report", help="Path to drift_report.json")
    parser.add_argument("--output-dir", default=None, help="Output directory for playbooks")
    args = parser.parse_args()

    with open(args.drift_report) as f:
        report = json.load(f)

    out = args.output_dir or os.path.join(os.path.dirname(os.path.dirname(args.drift_report)), "playbooks")
    ensure_dir(out)

    print(f"Generating Ansible playbooks in {out}/")
    gen_site_playbook(out)
    gen_tools_role(report.get("tools", {}), out)
    gen_packages_role(report.get("packages", {}), out)
    gen_network_role(report.get("network", {}), out)
    gen_kernel_role(report.get("kernel", {}), out)
    gen_cloudera_role(report.get("cloudera", {}), out)
    print(f"\nDone. Run:\n  ansible-playbook -i inventory/hosts.ini {out}/site.yml --check --diff")


if __name__ == "__main__":
    main()
