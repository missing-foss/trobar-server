#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Fail when a package in package-lock.json declares an install script.

    python3 dev/check_install_scripts.py [LOCKFILE]

.npmrc turns install scripts off (ignore-scripts=true), so a package that
needs one to work would install broken, and quietly. npm records the fact
in the lock file as `hasInstallScript`. A dependency update that brings one
in is a decision to take on purpose, not something that slips through with
a version bump: this names each such package and fails.

ALLOWED lists the packages accepted anyway, each with its reason. Adding
one is a maintainer decision.
"""

import json
import sys
from pathlib import Path

ALLOWED: dict[str, str] = {}


def offenders(lock: dict) -> list[str]:
    found = []
    for path, meta in sorted(lock.get("packages", {}).items()):
        if path and meta.get("hasInstallScript"):
            name = path.rsplit("node_modules/", 1)[-1]
            if name not in ALLOWED:
                found.append(f"{name} {meta.get('version', '?')} ({path})")
    return found


def main(argv: list[str]) -> int:
    lockfile = Path(argv[1] if len(argv) > 1 else "package-lock.json")
    lock = json.loads(lockfile.read_text(encoding="utf-8"))
    packages = len(lock.get("packages", {})) - 1
    if packages <= 0:
        print(f"{lockfile}: no packages listed; nothing was checked")
        return 1
    bad = offenders(lock)
    for line in bad:
        print(f"install script: {line}")
    if bad:
        print(f"{len(bad)} package(s) declare an install script, which .npmrc turns off. "
              "Accept each on purpose (ALLOWED in this file) or keep the old version.")
        return 1
    print(f"ok: none of {packages} packages in {lockfile} declares an install script")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
