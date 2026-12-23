#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Say whether a push to main re-tests a tree a pull request already tested.

    python3 dev/guards/tested-tree.py JOB [JOB...]

Runs as the one step of a `tested-tree` job in a forge workflow, after
actions/checkout. It writes `tested=true` or `tested=false` to
$GITHUB_OUTPUT, and heavy jobs skip on `true`:

    needs: tested-tree
    if: ${{ !cancelled() && needs.tested-tree.outputs.tested != 'true' }}

It writes `tested=true` only when ALL of these hold:

  1. the run is a `push` (anything else: false);
  2. the pushed commit is the merge commit of a merged pull request
     (`/commits/{sha}/pull` names it, and its merge_commit_sha is this sha);
  3. the pushed commit's tree equals the tree of that pull request's
     refs/pull/N/head, both computed by git here;
  4. on that head, for EVERY JOB named on the command line, a status
     `<workflow> / JOB (pull_request)` exists, and every such status is
     `success`.

Anything else writes false: another event, no pull request, a different tree,
an API or git call that fails or returns something unreadable, a status that
is missing or not success, no JOB named at all. It FAILS TOWARD RUNNING.

It always exits 0. A gate job that failed would turn main's status red with
nothing wrong, and leave its dependants to the workflow's `if:` semantics, so
it does not fail: every problem is a `false` and a log line saying why. That
covers everything raised inside it, an exit or an interrupt included, a log
line that cannot be printed, and an output file that cannot be written. A log
line that cannot be printed also makes the answer false: a skip is never left
unexplained. (The `!cancelled() &&` above is the second half of that: should
the job fail anyway, the heavy job still runs.)

It checks its own copy before deciding: dev/guards/VERSIONS, next to it, must
name it, and dev/guards/verify-vendored.sh, also next to it, must pass. Any
vendored guard that drifted makes the answer false rather than let a changed
copy decide which jobs run. So the gate job needs no verify-vendored.sh step
of its own, which would fail the job; the drift itself stays red where the
repository already runs that script.

What the script cannot catch is a gate that never starts (no python3, a file
missing). The step covers that in shell:

    run: python3 dev/guards/tested-tree.py e2e || { echo "TESTED-TREE: tested=false: the gate exited $?"; echo tested=false >> "$GITHUB_OUTPUT"; }

ONLY JOBS WHOSE PUSH RUN DOES NOTHING BUT RE-TEST MAY BE GATED. A job that
uploads an artifact, keeps a build, or does anything else only on a push or a
dispatch must move that work to an ungated job first; gating it would stop
that work silently.

JOB arguments: unlike the guards a dev/verify.sh runs, this has one call site,
the workflow, and the jobs it vouches for are that call site's to name. They
are the job names as they appear in the status context, normally the job id.
A status is matched by its ` / JOB (pull_request)` ending, whatever workflow
wrote it: the runner's GITHUB_WORKFLOW is not promised to be the workflow
`name:` the context starts with. A same-named job in another workflow must
then be green too, which errs toward running.

Environment, all set by the runner except the token:
  GITHUB_EVENT_NAME, GITHUB_SHA, GITHUB_REPOSITORY, GITHUB_SERVER_URL,
  GITHUB_API_URL (optional; default $GITHUB_SERVER_URL/api/v1),
  GITHUB_OUTPUT, and
  GITHUB_TOKEN: pass `${{ github.token }}` in the step's env.

The token never reaches an argv: the API calls set the header inside this
process, and git gets it through GIT_CONFIG_COUNT/KEY/VALUE in its
environment, never through `-c`.

The forge's API is not asked for a tree: on this forge both
`/git/commits/{sha}` and `/git/trees/{sha}` report the COMMIT's sha where the
tree's belongs. git computes both trees.
"""

import json
import os
import pathlib
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 30


class No(Exception):
    """A reason the answer is false."""


def log(msg):
    """Print one log line; False when it could not be printed."""
    try:
        print(f"TESTED-TREE: {msg}", flush=True)
    except BaseException:  # noqa: BLE001 -- a log line never fails the job
        return False
    return True


def env(name):
    value = os.environ.get(name, "")
    if not value:
        raise No(f"{name} is not set")
    return value


def api_get(api, token, path):
    req = urllib.request.Request(api + path)
    req.add_header("Accept", "application/json")
    if token:
        req.add_header("Authorization", f"token {token}")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        raise No(f"GET {path} answered HTTP {e.code}") from None
    except (urllib.error.URLError, OSError) as e:
        raise No(f"GET {path} failed: {e}") from None
    try:
        return json.loads(body)
    except ValueError:
        raise No(f"GET {path} returned something that is not JSON") from None


def git(args, extra_env=None):
    try:
        r = subprocess.run(["git", *args], check=False, capture_output=True,
                           text=True, timeout=300,
                           env={**os.environ, **(extra_env or {})})
    except (OSError, subprocess.TimeoutExpired) as e:
        raise No(f"git {args[0]} could not run: {e}") from None
    if r.returncode != 0:
        raise No(f"git {args[0]} failed: {r.stderr.strip()[-300:]}")
    return r.stdout.strip()


def fetch_head_tree(server, repo, token, number):
    url = f"{server}/{repo}.git"
    ref = f"refs/pull/{number}/head"
    # Same key as actions/checkout's persisted header. The empty value first
    # resets the list, so a persisted header is not sent alongside this one.
    key = f"http.{server}/.extraheader"
    auth = {"GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": key, "GIT_CONFIG_VALUE_0": "",
            "GIT_CONFIG_KEY_1": key,
            "GIT_CONFIG_VALUE_1": f"Authorization: token {token}"}
    git(["fetch", "--no-tags", "--depth=1", url, ref], auth)
    return git(["rev-parse", "FETCH_HEAD"]), git(["rev-parse", "FETCH_HEAD^{tree}"])


def head_statuses(api, token, repo, head):
    """Latest status per context on head, paged until a short page."""
    found = {}
    page = 1
    while True:
        d = api_get(api, token,
                    f"/repos/{repo}/commits/{head}/status?limit=50&page={page}")
        if not isinstance(d, dict) or not isinstance(d.get("statuses"), list):
            raise No(f"the status of {head} is unreadable")
        for s in d["statuses"]:
            if isinstance(s, dict) and "context" in s:
                found.setdefault(s["context"], s.get("status"))
        if len(d["statuses"]) < 50 or page >= 20:
            return found
        page += 1


def check_own_copy():
    """VERSIONS names this file once, and verify-vendored.sh passes.

    The hashing is verify-vendored.sh's, not repeated here: one arithmetic,
    the one every repository already runs."""
    me = pathlib.Path(__file__).resolve()
    guards = me.parent
    try:
        lines = (guards / "VERSIONS").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError) as e:
        raise No(f"cannot check this copy against VERSIONS: {e}") from None
    named = sum(1 for line in lines if line.split()[:1] == [me.name])
    if named != 1:
        raise No(f"VERSIONS names {me.name} {named} time(s), not once")
    try:
        r = subprocess.run([str(guards / "verify-vendored.sh")], check=False,
                           capture_output=True, text=True, timeout=60,
                           cwd=guards.parent.parent)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise No(f"verify-vendored.sh could not run: {e}") from None
    if r.returncode != 0:
        lines = r.stderr.strip().splitlines() or ["no reason given"]
        raise No(f"verify-vendored.sh failed: {lines[0][-300:]}")


def decide(jobs):
    if not jobs:
        raise No("no job named: nothing to vouch for")
    check_own_copy()
    event = env("GITHUB_EVENT_NAME")
    if event != "push":
        raise No(f"event is {event}, not push")
    sha = env("GITHUB_SHA")
    repo = env("GITHUB_REPOSITORY")
    server = env("GITHUB_SERVER_URL").rstrip("/")
    token = env("GITHUB_TOKEN")
    api = (os.environ.get("GITHUB_API_URL") or f"{server}/api/v1").rstrip("/")

    pr = api_get(api, token, f"/repos/{repo}/commits/{sha}/pull")
    if not isinstance(pr, dict):
        raise No("the pull request answer is unreadable")
    number = pr.get("number")
    if not isinstance(number, int) or isinstance(number, bool):
        raise No("the pull request answer has no number")
    if pr.get("merged") is not True:
        raise No(f"#{number} is not merged")
    if pr.get("merge_commit_sha") != sha:
        raise No(f"#{number}'s merge commit is {pr.get('merge_commit_sha')}, not {sha}")
    api_head = (pr.get("head") or {}).get("sha")

    tree = git(["rev-parse", f"{sha}^{{tree}}"])
    head, head_tree = fetch_head_tree(server, repo, token, number)
    if api_head != head:
        raise No(f"#{number}'s head is {api_head} by the API, {head} by git")
    if tree != head_tree:
        raise No(f"tree {tree} of {sha} differs from tree {head_tree} of "
                 f"#{number} head {head}")

    statuses = head_statuses(api, token, repo, head)
    passed = []
    for job in jobs:
        ending = f" / {job} (pull_request)"
        mine = sorted(c for c in statuses if c.endswith(ending))
        if not mine:
            raise No(f"no '*{ending}' status on {head}")
        for context in mine:
            if statuses[context] != "success":
                raise No(f"{context} on {head} is {statuses[context]}")
        passed += mine
    names = ", ".join(passed)
    return (f"{sha} is #{number}'s merge, same tree {tree} as head {head}, "
            f"where {names} passed")


def main(argv):
    try:
        # A name or message the log's encoding cannot show is escaped, not
        # raised.
        sys.stdout.reconfigure(errors="backslashreplace")
    except BaseException:  # noqa: BLE001, S110 -- the log is best effort
        pass
    tested, why = "false", "the gate stopped before it decided"
    try:
        why = decide(argv[1:])
        tested = "true"
    except No as e:
        why = str(e)
    except BaseException as e:  # noqa: BLE001 -- anything unforeseen means run
        why = f"unexpected {type(e).__name__}: {e}"
    if not log(f"tested={tested}: {why}"):
        tested = "false"  # a skip nobody can read the reason for: run
    try:
        out = os.environ.get("GITHUB_OUTPUT", "")
        if not out:
            log("GITHUB_OUTPUT is not set: no output written, so gated jobs run")
            return 0
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"tested={tested}\n")
    except BaseException as e:  # noqa: BLE001 -- not written means run
        log(f"could not write the output ({type(e).__name__}: {e}): gated jobs run")
    return 0


if __name__ == "__main__":
    try:
        main(sys.argv)
    except BaseException:  # noqa: BLE001, S110 -- main catches; this is the last word
        pass
    # Not sys.exit: an interpreter that fails to flush stdout at exit (a closed
    # pipe) turns exit 0 into 120. Everything was flushed or closed above.
    os._exit(0)
