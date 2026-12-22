#!/usr/bin/env python3
"""Fail if Renovate would still open PRs for a disabled host or app.

Hosts with `lxc_disabled: true` must be listed in renovate.json's disabled-hosts rule.
Apps with `enabled: false` must not carry a `# renovate:` comment.
"""

import json
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
INVENTORY = REPO_ROOT / "ansible/inventory"
RULE = "Disabled hosts - no updates"


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def disabled_hosts() -> set[str]:
    return {
        f"{path.parent.relative_to(REPO_ROOT)}/**"
        for path in INVENTORY.glob("host_vars/*/disabled.yml")
        if (yaml.load(path.read_text(), Loader) or {}).get("lxc_disabled")
    }


def ignored_hosts() -> set[str]:
    text = (REPO_ROOT / "renovate.json").read_text()
    config = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
    for rule in config["packageRules"]:
        if rule.get("description") == RULE and rule.get("enabled") is False:
            return set(rule["matchFileNames"])
    return set()


def app_blocks(node: yaml.Node):
    """Yield (name, block, first line, last line) for each entry under podman_apps."""
    if not isinstance(node, yaml.MappingNode):
        return
    for key, value in node.value:
        if key.value == "podman_apps" and isinstance(value, yaml.MappingNode):
            for name, block in value.value:
                if isinstance(block, yaml.MappingNode):
                    yield name.value, block, name.start_mark.line, block.end_mark.line


def tracked_disabled_apps() -> list[str]:
    found = []
    for path in sorted(INVENTORY.glob("**/*.yml")):
        data = path.read_bytes()
        if data.startswith(b"\x00GITCRYPT") or b"podman_apps:" not in data:
            continue
        text = data.decode()
        lines = text.splitlines()
        for name, block, start, end in app_blocks(yaml.compose(text, Loader)):
            fields = {k.value: v.value for k, v in block.value if isinstance(v, yaml.ScalarNode)}
            if str(fields.get("enabled", "true")).lower() in ("false", "no", "off"):
                if any("# renovate:" in line for line in lines[start:end]):
                    found.append(f"{path.relative_to(REPO_ROOT)}: {name}")
    return found


def main() -> int:
    disabled, ignored = disabled_hosts(), ignored_hosts()
    problems = [f"disabled but still tracked by Renovate: {h}" for h in sorted(disabled - ignored)]
    problems += [f"ignored by Renovate but not disabled: {h}" for h in sorted(ignored - disabled)]
    problems += [f"disabled app has a renovate comment: {a}" for a in tracked_disabled_apps()]
    for problem in problems:
        print(f"::error file=renovate.json::{problem}")
    if not problems:
        print(f"Renovate ignores all {len(disabled)} disabled hosts and no disabled app is tracked.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
