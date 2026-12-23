#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CI, in the prebuilt job image: fail when a distribution is installed that
the requirement files no longer ask for.

The image is built from main's requirements, and `pip install -r` never
uninstalls anything. So a pull request that drops a package while code still
imports it would run its tests in an image that still has it, go green, and
turn main red only after the merge, when the image is rebuilt without it.
This makes the installed set answer to the files instead.

Allowed: every package the files pin, the CI's own tools (pip-tools, which
the drift guard runs, and pip, setuptools, wheel), and everything those
require, as their installed metadata says (markers evaluated for this
interpreter; optional extras not followed). Anything else installed fails,
by name. Standard library plus `packaging`, which pip-tools brings.

    python3 dev/check_installed_set.py app/requirements.txt app/requirements-dev.txt
"""
import re
import sys
from importlib import metadata

from packaging.requirements import Requirement

#: Installed by and for the CI itself, not by the requirement files.
CI_TOOLS = ("pip-tools", "pip", "setuptools", "wheel")


def canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def pinned(path: str) -> set[str]:
    """The package names a requirements file pins (`name==...`)."""
    names = set()
    for line in open(path, encoding="utf-8"):
        m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*==", line)
        if m:
            names.add(canon(m.group(1)))
    return names


def closure(roots: set[str], installed: dict[str, metadata.Distribution]) -> set[str]:
    seen, todo = set(), list(roots)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        dist = installed.get(name)
        if dist is None:
            continue
        for spec in dist.requires or []:
            req = Requirement(spec)
            if req.marker is not None and not req.marker.evaluate({"extra": ""}):
                continue
            todo.append(canon(req.name))
    return seen


def main(paths: list[str]) -> int:
    if not paths:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        return 2
    installed = {canon(d.metadata["Name"]): d for d in metadata.distributions()}
    roots = set(CI_TOOLS)
    for path in paths:
        roots |= pinned(path)
    allowed = closure(roots, installed)
    extra = sorted(set(installed) - allowed)
    print(f"GUARD installed-set: {len(installed)} installed, {len(allowed & set(installed))} asked for "
          f"by {', '.join(paths)} or the CI's tools")
    if extra:
        for name in extra:
            print(f"::error::{name} is installed, but nothing in {', '.join(paths)} asks for it any more. "
                  "The job image still has it from main; a test that imports it would pass here and fail "
                  "on main once the image is rebuilt.")
        return 1
    print("GUARD installed-set: OK, nothing installed beyond what the files ask for")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
