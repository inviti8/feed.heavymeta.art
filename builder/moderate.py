#!/usr/bin/env python3
"""Moderation lists: the readers build.py uses and the edits moderate.yml makes.

See docs/DESIGN.md section 6.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODERATION_DIR = ROOT / "moderation"

REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")

BLOCKED_REPOS = "blocked-repos.txt"
BLOCKED_ACCOUNTS = "blocked-accounts.txt"
MATURE_REPOS = "mature-repos.txt"
APPROVED_ACCOUNTS = "approved-accounts.txt"
CONFIG = "config.yml"

CONFIG_DEFAULTS = {"paused": False, "hold_new_accounts": False}


# ---------------------------------------------------------------- reading

def read_list(path: Path) -> list[str]:
    """Entries of a list file: the first word of each line; a hash sign starts a comment."""
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split("#", 1)[0].split()
        if words:
            entries.append(words[0])
    return entries


def read_config(path: Path) -> dict[str, bool]:
    """Read config.yml: flat "key: true" or "key: false" lines only.

    Anything else raises, so a typo in the kill switch fails the build loudly
    instead of being read as "not paused".
    """
    config = dict(CONFIG_DEFAULTS)
    if not path.exists():
        return config
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = line.split("#", 1)[0].strip()
        if not text:
            continue
        key, sep, value = text.partition(":")
        key, value = key.strip(), value.strip().lower()
        if not sep or value not in ("true", "false"):
            raise ValueError(f"{path.name} line {number}: expected 'key: true' or 'key: false'")
        config[key] = value == "true"
    return config


def _account_ids(path: Path) -> set[int]:
    ids = set()
    for entry in read_list(path):
        if not entry.isdigit():
            raise ValueError(f"{path.name}: '{entry}' is not a numeric account id")
        ids.add(int(entry))
    return ids


@dataclass
class Moderation:
    paused: bool = False
    hold_new_accounts: bool = False
    blocked_repos: set[str] = field(default_factory=set)      # lower-case account/site-name
    blocked_accounts: set[int] = field(default_factory=set)   # numeric account ids
    mature_repos: set[str] = field(default_factory=set)       # lower-case account/site-name
    approved_accounts: set[int] = field(default_factory=set)  # numeric account ids

    @classmethod
    def load(cls, directory: Path = MODERATION_DIR) -> "Moderation":
        config = read_config(directory / CONFIG)
        return cls(
            paused=config["paused"],
            hold_new_accounts=config["hold_new_accounts"],
            blocked_repos={e.lower() for e in read_list(directory / BLOCKED_REPOS)},
            blocked_accounts=_account_ids(directory / BLOCKED_ACCOUNTS),
            mature_repos={e.lower() for e in read_list(directory / MATURE_REPOS)},
            approved_accounts=_account_ids(directory / APPROVED_ACCOUNTS),
        )


# ---------------------------------------------------------------- editing

def _one_line(text: str, limit: int = 200) -> str:
    return " ".join(text.split())[:limit]


def add_entry(path: Path, entry: str, comment: str = "") -> bool:
    """Append an entry. Returns False when it is already there."""
    if entry.lower() in {e.lower() for e in read_list(path)}:
        return False
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    comment = _one_line(comment)
    text += f"{entry}  # {comment}\n" if comment else f"{entry}\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return True


def remove_entry(path: Path, entry: str) -> bool:
    """Remove every line for an entry. Returns False when there was none."""
    if not path.exists():
        return False
    kept, removed = [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split("#", 1)[0].split()
        if words and words[0].lower() == entry.lower():
            removed = True
        else:
            kept.append(line)
    if removed:
        path.write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")
    return removed


def lookup_account(name: str, token: str | None = None) -> tuple[int, str]:
    """Numeric id and current name of a GitHub account."""
    request = urllib.request.Request(
        f"https://api.github.com/users/{name}",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "inkternity-feed-moderation",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        raise SystemExit(f"Could not look up account '{name}': HTTP {error.code}")
    return int(data["id"]), str(data["login"])


REPO_ACTIONS = {
    "block-repo": (BLOCKED_REPOS, True),
    "unblock-repo": (BLOCKED_REPOS, False),
    "mark-mature": (MATURE_REPOS, True),
    "unmark-mature": (MATURE_REPOS, False),
}
ACCOUNT_ACTIONS = {
    "block-account": (BLOCKED_ACCOUNTS, True),
    "unblock-account": (BLOCKED_ACCOUNTS, False),
    "approve-account": (APPROVED_ACCOUNTS, True),
    "unapprove-account": (APPROVED_ACCOUNTS, False),
}


def apply(action: str, target: str, reason: str = "", actor: str = "",
          directory: Path = MODERATION_DIR, lookup=lookup_account,
          today: str | None = None) -> str:
    """Make one list edit. Returns a one-line summary of what happened."""
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    target = target.strip()
    note = _one_line(" - ".join(p for p in (reason.strip(), today, f"by {actor}" if actor else "") if p))

    if action in REPO_ACTIONS:
        if not REPO_RE.match(target):
            raise SystemExit(f"'{target}' is not of the form account/site-name")
        filename, adding = REPO_ACTIONS[action]
        entry, label = target, target
    elif action in ACCOUNT_ACTIONS:
        filename, adding = ACCOUNT_ACTIONS[action]
        if target.startswith("id:") and target[3:].isdigit():
            # A deleted or renamed account can no longer be looked up by its old name.
            entry, label = target[3:], target
        else:
            if not ACCOUNT_RE.match(target):
                raise SystemExit(f"'{target}' is not an account name (or id:<number>)")
            account_id, login = lookup(target)
            entry, label = str(account_id), f"{login} ({account_id})"
            note = _one_line(f"{login} - {note}")
    else:
        raise SystemExit(f"Unknown action '{action}'")

    path = directory / filename
    changed = add_entry(path, entry, note) if adding else remove_entry(path, entry)
    return f"{action} {label}: {'done' if changed else 'no change, the list already said so'}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=sorted({**REPO_ACTIONS, **ACCOUNT_ACTIONS}))
    parser.add_argument("target", help="account/site-name, an account name, or id:<account id>")
    parser.add_argument("--reason", default="")
    parser.add_argument("--actor", default=os.environ.get("GITHUB_ACTOR", ""))
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN")
    print(apply(args.action, args.target, args.reason, args.actor,
                lookup=lambda name: lookup_account(name, token)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
