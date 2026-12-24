"""Lost the phone: turn the phone code off from the server itself.

    sudo /path/to/backend/.venv/bin/python /path/to/backend/lock_reset.py

Needs access to the database, so only someone who can already run commands on
the server can use it. Sign in with the password afterwards and set the phone
code up again.
"""

import os
import sqlite3
import sys

import lock
from envvars import env

DB_PATH = env("DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "history.db")


def main() -> int:
    if not os.path.isfile(DB_PATH):
        print(f"No database at {DB_PATH}")
        return 1
    try:
        count = lock.remove(DB_PATH)
    except sqlite3.Error as e:
        print(f"Could not change the database: {e}")
        return 1
    print(f"Phone code turned off for {count} account(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
