
"""Check approved versions and options against a resolved Conan host graph."""

import argparse
import json
import sys
from pathlib import Path


def check_policy(graph, rules):
    nodes = [node for node in graph["graph"]["nodes"].values() if node["context"] == "host"]
    issues = []
    for name, rule in rules["host_packages"].items():
        matches = [node for node in nodes if node.get("name") == name]
        if len(matches) != 1:
            issues.append(f"{name}: expected one host node, found {len(matches)}")
            continue
        node = matches[0]
        if node["version"] != rule["version"]:
            issues.append(f"{name}: expected version {rule['version']}, found {node['version']}")
        for option, expected in rule.get("options", {}).items():
            actual = (node.get("options") or {}).get(option)
            if actual != expected:
                issues.append(f"{name}:{option}: expected {expected}, found {actual}")
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("--policy", type=Path, default=Path(__file__).with_name("policy.json"))
    args = parser.parse_args()
    graph = json.loads(args.graph.read_text(encoding="utf-8-sig"))
    rules = json.loads(args.policy.read_text(encoding="utf-8"))
    issues = check_policy(graph, rules)
    for issue in issues:
        print(issue, file=sys.stderr)
    return int(bool(issues))


if __name__ == "__main__":
    sys.exit(main())
