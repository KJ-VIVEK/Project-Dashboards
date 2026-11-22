"""Snapshot every user's database.   python backup.py [--keep 30]

Use it from cron / a systemd timer, or let push.sh call it before each `git push`.
Point HEALTH_BACKUP_DIR at a folder that is synced elsewhere (an external disk, Syncthing) so a lost laptop does
not mean lost data. Backups hold health data: keep them somewhere private.
"""
import sys

import db


def main():
    keep = int(sys.argv[sys.argv.index("--keep") + 1]) if "--keep" in sys.argv else 30
    users = db.list_users()
    if not users:
        print("No users found in", db.DATA_DIR)
    for u in users:
        print(f"{u['name']:<20} -> {db.backup(u['path'], keep, reason='manual')}")


if __name__ == "__main__":
    main()
