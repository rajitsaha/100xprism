#!/usr/bin/env python3
"""Compatibility stub for updating from 100xprism 3.5-3.6. Collects nothing.

The token collector moved to prism-ledger. This file stays because the updater in those
releases runs `scripts/token-collector.py` from the NEW version before it pulls: without it,
`100xprism update` on macOS would stop there and could never reach this version.

It copies the existing history database into place, so nothing is lost and prism-ledger can
import it, and otherwise does nothing. The old background job may call it once a minute until
`100xprism update` or `install` from this version removes that job.

Delete it when updating from 3.6 no longer matters.
"""
import argparse
import os
import sqlite3
import sys


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--db")
    parser.add_argument("--backup-from")
    args, _ = parser.parse_known_args(argv)  # the old updater's other flags need nothing here
    if args.db and args.backup_from and os.path.exists(args.backup_from):
        source, target = sqlite3.connect(args.backup_from), sqlite3.connect(args.db)
        try:
            source.backup(target)
            target.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            source.close()
            target.close()
        os.chmod(args.db, 0o600)
    return 0


if __name__ == "__main__":
    sys.exit(main())
