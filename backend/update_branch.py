"""Which branch of the repository the software updater follows.

Chosen under Settings, Software updates and kept in the settings table. The
default is main. A branch is only ever a place to look for a signed release tag:
whatever is chosen, the updater installs a version only when its tag is signed by
a trusted key and sits in that branch's history (scripts/update_worker.py).
"""

import json
import os
import re
import sqlite3
import subprocess
import time
from typing import List, Optional, Tuple

KEY = "update_branch"
DEFAULT = "main"
CACHE_SECONDS = 300
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
_cache = {"at": 0.0, "root": None, "branches": [], "error": None}


def valid(value) -> bool:
    """A branch name Git accepts and a command line cannot misread. The same rules
    as branch_name() in scripts/update_worker.py, which checks it again."""
    if (not isinstance(value, str) or not _NAME.fullmatch(value) or ".." in value
            or value.endswith((".", "/"))):
        return False
    return all(part and not part.startswith(".") and not part.endswith(".lock")
               for part in value.split("/"))


def read(db_path: str) -> str:
    """The saved branch, else main."""
    try:
        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (KEY,)).fetchone()
        finally:
            conn.close()
        if row:
            saved = json.loads(row[0])
            if valid(saved):
                return saved
    except (sqlite3.Error, ValueError, TypeError):
        pass
    return DEFAULT


def write(db_path: str, branch: str) -> None:
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                         (KEY, json.dumps(branch)))
    finally:
        conn.close()


def checkout_branch(root: str) -> str:
    """The branch a checkout is on, read from .git without running git. "" when detached."""
    try:
        with open(os.path.join(root, ".git", "HEAD")) as f:
            head = f.read().strip()
    except OSError:
        return ""
    return head[len("ref: refs/heads/"):] if head.startswith("ref: refs/heads/") else ""


def remote_branches(root: str, fresh: bool = False) -> Tuple[List[str], Optional[str]]:
    """The branches origin has, asked of the dashboard's own checkout (cached for five
    minutes). Returns (branches, error): on a failure the old list, if any, and why."""
    now = time.monotonic()
    if (not fresh and _cache["root"] == root and _cache["at"] and now - _cache["at"] < CACHE_SECONDS
            and not _cache["error"]):
        return list(_cache["branches"]), None
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--heads", "--refs", "origin"], cwd=root, timeout=20,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired):
        return list(_cache["branches"]), "Could not run git or reach origin"
    if result.returncode != 0:
        return list(_cache["branches"]), "Origin did not answer"
    names = []
    for line in result.stdout.splitlines():
        _, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/heads/")
        if valid(name):
            names.append(name)
    names.sort(key=lambda n: (n != DEFAULT, n))
    _cache.update(at=now, root=root, branches=names, error=None)
    return list(names), None
