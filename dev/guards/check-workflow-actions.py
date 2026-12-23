#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Fail when a GitHub workflow uses an action GitHub would refuse or deprecate.

    dev/guards/check-workflow-actions.py

Run from the root of a tree with NO arguments: that is how a gate calls it
(dev-guards rule 1). It needs nothing around it: no dev/ directory, no git, no
network and only the Python standard library, so a publication gate can run it
on a bare exported tree as well as a repository's own gates. FILE arguments
exist for a human checking something by hand; a gate never passes them.

The forge cannot run .github/workflows, so nothing looks at them until they
are public, and GitHub refuses a disallowed action only when the run starts.
This reads every .github/workflows/*.yml|*.yaml and every in-tree composite
action under .github/actions/ (action.yml|action.yaml), and fails when a
`uses:`

  1. names an action outside ALLOWED below. ALLOWED must match the
     organisation's Actions allow-list, which cannot be read without org admin
     rights, so it is kept by hand. Adding an entry is a maintainer decision:
     the pull request that adds one is parked for the maintainer, who checks
     the organisation setting then. Local `./` references are always allowed.
     `docker://` references are not on the list, so they fail.
  2. is not pinned to a full 40-character commit SHA.
  3. is an action listed in NODE24_FROM on a major below the one shown. Below
     that major, the action runs on Node.js 20 or older, which GitHub has
     deprecated. A SHA does not say which major it is, so for these actions the
     pin must carry its version as a trailing comment (`@<sha> # v5.1.0`), and
     a pin without one fails: the guard cannot tell its major. The comment is
     taken as written. Whether it matches the SHA is not checked, which would
     need the network.

The parser reads `uses:` lines in block style, with the value on the same
line (`- uses: x` or `uses: x`). Any other line carrying a `uses` key fails as
unreadable rather than being skipped: a quoted key, a space before the colon,
the value on the next line, or YAML flow style (`{uses: x}`). So does a `run:`
or other line that merely contains `uses:`, which is the safe direction.

Anything that cannot be read is a failure, never a pass: no .github/workflows/
directory, no workflow file in it, or no `uses:` at all. A guard that cannot
look must not report that it saw nothing. A tree with no GitHub workflows
therefore does not run this guard.
"""
import argparse
import pathlib
import re
import sys

# Rule 1. Owners and actions in use when this guard was written; see the
# docstring before adding one. "owner/" allows every action of that owner,
# "owner/repo" one repository (and the actions under it).
ALLOWED = (
    "actions/",                      # created by GitHub
    "github/",                       # created by GitHub
    "hacs/action",
    "home-assistant/actions",
    "ossf/scorecard-action",
    "subosito/flutter-action",
)

# Rule 3. The first major from which this action and every later major run on
# node24, read from each major's latest tag's action.yml (`runs.using`) on
# 2026-11-14. A composite is listed by what it calls. Actions that run in
# Docker or as composites of nothing listed here have no entry.
NODE24_FROM = {
    "actions/cache": 5,
    "actions/checkout": 5,
    "actions/deploy-pages": 5,
    "actions/download-artifact": 7,
    "actions/setup-java": 5,
    "actions/setup-node": 5,
    "actions/setup-python": 6,
    "actions/upload-artifact": 6,
    "actions/upload-pages-artifact": 5,   # its v5 calls upload-artifact v7
    "github/codeql-action": 4,            # every sub-action shares the major
}

USES = re.compile(
    r"""^\s*(?:-\s+)?uses:\s*(?P<q>["']?)(?P<ref>[^\s"'#]+)(?P=q)"""
    r"""\s*(?:#\s*(?P<comment>.*))?$"""
)
# Any `uses` key at all, however written. A line this finds and USES does not
# read is a failure: a guard must not pass a step it never looked at.
ANY_USES = re.compile(r"""(?:^|[\s{,\-])["']?uses["']?\s*:""")
SHA = re.compile(r"[0-9a-f]{40}")
MAJOR = re.compile(r"v(\d+)(?:\.\d+)*\b")


TAG = "GUARD workflow-actions"


def shown_path(path, root):
    return path.relative_to(root) if path.is_relative_to(root) else path


def files_in(root):
    wf = root / ".github" / "workflows"
    if not wf.is_dir():
        raise LookupError(f"no .github/workflows/ directory under {root.resolve()}")
    found = sorted(
        p for p in wf.iterdir() if p.is_file() and p.suffix in (".yml", ".yaml")
    )
    if not found:
        raise LookupError(f"no .yml or .yaml file in {wf}")
    actions = root / ".github" / "actions"
    if actions.is_dir():
        found += sorted(
            p
            for p in actions.rglob("action.y*ml")
            if p.name in ("action.yml", "action.yaml")
        )
    return found


def repo_of(action):
    """owner/repo of an owner/repo[/path] reference."""
    return "/".join(action.split("/")[:2])


def allowed(action):
    return any(
        action.startswith(a) if a.endswith("/") else repo_of(action) == a
        for a in ALLOWED
    )


def check_line(ref, comment):
    """The rule failures for one `uses:` reference, as strings; [] when clean."""
    if ref.startswith("./"):
        return []
    if ref.startswith("docker://"):
        return ["not on the allow-list (docker:// image)"]
    action, at, version = ref.partition("@")
    if not at or action.count("/") < 1:
        return ["cannot be read as owner/repo@ref"]
    problems = []
    if not allowed(action):
        problems.append(f"{repo_of(action)} is not on the allow-list")
    if not SHA.fullmatch(version):
        problems.append(f"not pinned to a full commit SHA (@{version})")
    floor = NODE24_FROM.get(repo_of(action))
    if floor is not None:
        # An unpinned tag carries its own major; a SHA needs the comment.
        m = MAJOR.match(version) or MAJOR.match((comment or "").strip())
        if not m:
            problems.append(
                "no `# vN` version comment, so its Node.js runtime cannot be told "
                f"(needs v{floor} or later)"
            )
        elif int(m.group(1)) < floor:
            problems.append(
                f"v{m.group(1)} runs on Node.js 20 or older; "
                f"v{floor} or later runs on node24"
            )
    return problems


def check(paths, root):
    lines, failed, uses, runtime = [], 0, 0, 0
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            lines.append(f"{TAG}: FAIL {path}: cannot be read ({e})")
            failed += 1
            continue
        for n, raw in enumerate(text.splitlines(), 1):
            if raw.lstrip().startswith("#"):
                continue
            m = USES.match(raw)
            if not m:
                if ANY_USES.search(raw):
                    shown = shown_path(path, root)
                    lines.append(
                        f"{TAG}: FAIL {shown}:{n}: a `uses` key this guard cannot "
                        "read; write it as `- uses: owner/repo@<sha> # vN` on one line"
                    )
                    failed += 1
                continue
            uses += 1
            ref = m.group("ref")
            if repo_of(ref.partition("@")[0]) in NODE24_FROM:
                runtime += 1
            for why in check_line(ref, m.group("comment")):
                shown = shown_path(path, root)
                lines.append(f"{TAG}: FAIL {shown}:{n}: {ref}: {why}")
                failed += 1
    if uses == 0:
        lines.append(
            f"{TAG}: FAIL no `uses:` found in {len(paths)} file(s); "
            "nothing was checked"
        )
        return lines, 1
    if not failed:
        lines.append(
            f"{TAG}: OK {uses} `uses:` in {len(paths)} file(s): every one allowed "
            f"and SHA-pinned (local ./ excepted), {runtime} checked against the "
            "Node.js runtime table"
        )
    return lines, failed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="*", type=pathlib.Path,
                    help="check these files only (by hand; a gate passes none)")
    args = ap.parse_args(argv)
    root = pathlib.Path.cwd()
    try:
        paths = args.files or files_in(root)
    except LookupError as e:
        print(f"{TAG}: FAIL {e}; a guard that cannot look must not pass")
        return 1
    lines, failed = check(paths, root)
    print("\n".join(lines))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
