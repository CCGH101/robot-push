#!/usr/bin/env python3
"""Materialize src/common.py in every Telegram-bot project.

The single source of truth is shared/common.py at the repo root; each
project imports it as ``src.common``. The per-project copies are
gitignored build artifacts: deploy.sh vendors the file into deployed
directories automatically, and this script does the same for a local
repo checkout (run it once before running a project's selfcheck or
main module from the checkout).

Usage: python3 tools/sync_shared.py
"""
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MASTER = os.path.join(ROOT, "shared", "common.py")


def projects():
    out = []
    for name in sorted(os.listdir(ROOT)):
        if os.path.isfile(os.path.join(ROOT, name, "systemd", "install.sh")):
            out.append(name)
    return out


def main():
    if not os.path.isfile(MASTER):
        print(f"missing {MASTER}", file=sys.stderr)
        return 1
    for name in projects():
        dest = os.path.join(ROOT, name, "src", "common.py")
        if os.path.isdir(os.path.dirname(dest)):
            shutil.copyfile(MASTER, dest)
            print(f"{name}: src/common.py synced")
    return 0


if __name__ == "__main__":
    sys.exit(main())
