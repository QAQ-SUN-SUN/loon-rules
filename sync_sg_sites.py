#!/usr/bin/env python3
"""Auto-sync local websites deployed on SG VPS to GitHub Loon rule list.

Reads /usr/local/etc/xray/config.json to discover all domains routed to local
loopback services (freedom outbounds redirecting to 127.0.0.1 / ::1 / localhost),
merges any manual entries from extra-domains.txt, writes sg-local-sites.list,
and commits + pushes to GitHub if changed.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

REPO_DIR = pathlib.Path(__file__).resolve().parent
XRAY_CONFIG = pathlib.Path("/usr/local/etc/xray/config.json")
EXTRA_DOMAINS_FILE = REPO_DIR / "extra-domains.txt"
OUTPUT_FILE = REPO_DIR / "sg-local-sites.list"

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")
RULE_PREFIXES = (
    "DOMAIN,",
    "DOMAIN-SUFFIX,",
    "DOMAIN-KEYWORD,",
    "IP-CIDR,",
    "IP-CIDR6,",
)


def is_local_redirect(redirect: str) -> bool:
    if not isinstance(redirect, str):
        return False
    val = redirect.strip().lower()
    return any(val.startswith(f"{h}:") or val == h for h in LOCAL_HOSTS)


def xray_domain_to_loon_rule(entry: str) -> str | None:
    entry = entry.strip()
    if not entry or entry.startswith("geosite:") or entry.startswith("regexp:"):
        return None
    if entry.startswith("full:"):
        host = entry[len("full:"):].strip()
        return f"DOMAIN,{host}" if host else None
    if entry.startswith("domain:"):
        host = entry[len("domain:"):].strip()
        return f"DOMAIN-SUFFIX,{host}" if host else None
    if entry.startswith("keyword:"):
        kw = entry[len("keyword:"):].strip()
        return f"DOMAIN-KEYWORD,{kw}" if kw else None
    return f"DOMAIN-SUFFIX,{entry}"


def extract_xray_rules(config_path: pathlib.Path) -> set[str]:
    if not config_path.exists():
        return set()
    data = json.loads(config_path.read_text(encoding="utf-8"))

    local_outbounds: set[str] = set()
    for ob in data.get("outbounds", []):
        if ob.get("protocol") != "freedom":
            continue
        redirect = (ob.get("settings") or {}).get("redirect", "")
        tag = ob.get("tag")
        if tag and is_local_redirect(redirect):
            local_outbounds.add(tag)

    rules: set[str] = set()
    for rule in (data.get("routing") or {}).get("rules", []):
        if rule.get("outboundTag") not in local_outbounds:
            continue
        for dom in rule.get("domain", []) or []:
            loon_rule = xray_domain_to_loon_rule(dom)
            if loon_rule:
                rules.add(loon_rule)
    return rules


def extract_extra_rules(extra_path: pathlib.Path) -> set[str]:
    if not extra_path.exists():
        return set()
    rules: set[str] = set()
    for raw in extra_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if any(line.startswith(p) for p in RULE_PREFIXES):
            rules.add(line)
        else:
            rules.add(f"DOMAIN,{line}")
    return rules


def render_rule_file(rules: set[str]) -> str:
    header = [
        "# Auto-synced Loon rules for local websites deployed on SG VPS",
        "# Managed by sync_sg_sites.py (source: /usr/local/etc/xray/config.json + extra-domains.txt)",
    ]
    body = sorted(rules)
    return "\n".join(header + body) + "\n"


def run_git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=REPO_DIR,
        text=True,
        capture_output=True,
        check=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync SG local site rules to GitHub")
    parser.add_argument("--no-push", action="store_true", help="Write file without git commit/push")
    args = parser.parse_args()

    rules = extract_xray_rules(XRAY_CONFIG) | extract_extra_rules(EXTRA_DOMAINS_FILE)
    content = render_rule_file(rules)

    old_content = OUTPUT_FILE.read_text(encoding="utf-8") if OUTPUT_FILE.exists() else None
    changed = content != old_content
    if changed:
        OUTPUT_FILE.write_text(content, encoding="utf-8")
        print(f"Updated {OUTPUT_FILE.name} with {len(rules)} rules.")
    else:
        print(f"No rule changes ({len(rules)} rules).")

    if args.no_push:
        return 0

    status = run_git("status", "--porcelain", OUTPUT_FILE.name)
    if status.returncode != 0:
        print(status.stderr, file=sys.stderr)
        return status.returncode

    if status.stdout.strip():
        add = run_git("add", OUTPUT_FILE.name)
        if add.returncode != 0:
            print(add.stderr, file=sys.stderr)
            return add.returncode

        commit = run_git("commit", "-m", f"chore: sync sg-local-sites ({len(rules)} rules)")
        if commit.returncode != 0:
            print(commit.stderr, file=sys.stderr)
            return commit.returncode

    # Always ensure local main is pushed to origin/main (handles retry after transient failure)
    ahead = run_git("rev-list", "--count", "origin/main..HEAD")
    needs_push = ahead.returncode != 0 or ahead.stdout.strip() not in ("", "0")
    if needs_push:
        push = run_git("push", "-u", "origin", "main")
        if push.returncode != 0:
            print(push.stderr, file=sys.stderr)
            return push.returncode
        print("Pushed updates to origin/main.")
    else:
        print("Remote origin/main is already up to date.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
