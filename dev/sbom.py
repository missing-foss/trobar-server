#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write the release's SBOM: trobar-server-<version>.cdx.json, CycloneDX JSON.

    python3 dev/sbom.py OUT_DIR [--trivy PATH]

What it lists, and where each part comes from:

- the Python packages that ship: Trivy, on app/requirements.txt only (never
  the dev or docs requirements), with each pin's hashes added from that file,
  since Trivy drops them;
- the vendored files under app/static/, which no tool sees: the hand-kept
  fragment app/static/vendored.cdx.json, merged as it is;
- the Docker base image, by the digest the Dockerfile pins.

npm is not listed: package.json declares only dev tools (tests and lint), and
nothing from npm ships.

It fails closed, writing nothing, when Trivy fails, when the packages Trivy
lists are not exactly the pins in app/requirements.txt, or when any component
has no version.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "app" / "requirements.txt"
FRAGMENT = ROOT / "app" / "static" / "vendored.cdx.json"
DOCKERFILE = ROOT / "Dockerfile"
VERSION = ROOT / "VERSION"

_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)")
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")
_FROM = re.compile(r"^FROM\s+([^\s:@]+):([^\s@]+)@sha256:([0-9a-f]{64})\s*$", re.MULTILINE)


class SbomError(Exception):
    """The SBOM can't be trusted, so none is written."""


def norm(name: str) -> str:
    """A package name as PEP 503 compares it."""
    return re.sub(r"[-_.]+", "-", name).lower()


def pins(text: str) -> dict[str, tuple[str, list[str]]]:
    """name (normalised) -> (version, sha256 hashes), from a hash-pinned file.

    A requirement that is not an exact pin fails: Trivy leaves out what has
    no version, so it would be missing from both sides of the comparison,
    and from the SBOM."""
    out: dict[str, tuple[str, list[str]]] = {}
    current = None
    for line in text.splitlines():
        m = _PIN.match(line)
        if m:
            current = norm(m.group(1))
            out[current] = (m.group(2), [])
        elif line.startswith((" ", "\t")) and current:
            out[current][1].extend(_HASH.findall(line))
        else:
            current = None
            stripped = line.strip()
            if stripped and not stripped.startswith(("#", "-")):
                raise SbomError(f"a requirement that is not an exact pin: {stripped}")
    return out


def base_image(dockerfile: str) -> dict:
    """The Dockerfile's base image as a container component, by digest."""
    found = _FROM.findall(dockerfile)
    if len(found) != 1:
        raise SbomError(f"expected one FROM pinned by digest in the Dockerfile, found {len(found)}")
    name, tag, digest = found[0]
    return {
        "type": "container",
        "bom-ref": "base-image",
        "name": name,
        "version": f"{tag}@sha256:{digest}",
        "purl": f"pkg:oci/{name}@sha256%3A{digest}?repository_url=docker.io/library/{name}&tag={tag}",
        "hashes": [{"alg": "SHA-256", "content": digest}],
        "description": "The Docker image's base. Its Debian packages, and those the Dockerfile adds, are not listed: no file pins their versions.",
    }


def assemble(trivy_bom: dict, requirements: str, fragment: dict, dockerfile: str, version: str) -> dict:
    """The SBOM from Trivy's output and the repository's files."""
    want = pins(requirements)
    if not want:
        raise SbomError("app/requirements.txt has no pins")
    root = trivy_bom.get("metadata", {}).get("component")
    if not root:
        raise SbomError("Trivy's output has no root component")
    packages, others = [], []
    for c in trivy_bom.get("components", []):
        (packages if c.get("purl", "").startswith("pkg:pypi/") else others).append(c)
    got = {norm(c["name"]): c.get("version") for c in packages}
    if got != {k: v[0] for k, v in want.items()}:
        missing = sorted(set(want) - set(got))
        extra = sorted(set(got) - set(want))
        differ = sorted(k for k in set(got) & set(want) if got[k] != want[k][0])
        raise SbomError(f"Trivy's packages are not the pins: missing {missing}, extra {extra}, other version {differ}")
    for c in packages:
        c["hashes"] = [{"alg": "SHA-256", "content": h} for h in want[norm(c["name"])][1]]
    # Trivy's root is the scan, depending on the requirements file, which
    # depends on the packages. The SBOM's subject is the server itself: the
    # root keeps its bom-ref, takes the server's name and version, and
    # depends on the packages, the vendored files and the base image.
    lockfiles = [c for c in others if c.get("type") == "application"]
    if len(lockfiles) != 1 or len(others) != 1:
        raise SbomError(f"Trivy listed components other than the requirements file and packages: {[c.get('name') for c in others]}")
    vendored = fragment.get("components", [])
    if not vendored:
        raise SbomError("the vendored fragment lists no components")
    image = base_image(dockerfile)
    bom = dict(trivy_bom)
    bom["metadata"] = dict(trivy_bom["metadata"])
    bom["metadata"]["component"] = {
        "type": "application",
        "bom-ref": root["bom-ref"],
        "name": "trobar-server",
        "version": version,
        "purl": f"pkg:generic/trobar-server@{version}",
    }
    bom["components"] = packages + vendored + [image]
    gone = lockfiles[0]["bom-ref"]
    deps = [d for d in trivy_bom.get("dependencies", []) if d.get("ref") not in (root["bom-ref"], gone)]
    deps.insert(0, {"ref": root["bom-ref"], "dependsOn": [c["bom-ref"] for c in bom["components"]]})
    deps += [{"ref": c["bom-ref"], "dependsOn": []} for c in vendored + [image]]
    bom["dependencies"] = deps
    unversioned = [c.get("name") for c in bom["components"] if not c.get("version")]
    if unversioned:
        raise SbomError(f"components with no version: {unversioned}")
    return bom


def run_trivy(trivy: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "trivy.cdx.json"
        result = subprocess.run(
            [trivy, "fs", "--quiet", "--format", "cyclonedx", "--output", str(out), str(REQUIREMENTS)],
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0 or not out.exists():
            raise SbomError(f"Trivy failed ({result.returncode}): {result.stderr.strip()[-500:]}")
        return json.loads(out.read_text())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--trivy", default="trivy")
    args = ap.parse_args(argv)
    version = VERSION.read_text().strip()
    try:
        bom = assemble(
            run_trivy(args.trivy), REQUIREMENTS.read_text(), json.loads(FRAGMENT.read_text()),
            DOCKERFILE.read_text(), version,
        )
    except SbomError as e:
        print(f"sbom: FAIL -- {e}", file=sys.stderr)
        return 1
    args.out_dir.mkdir(parents=True, exist_ok=True)
    path = args.out_dir / f"trobar-server-{version}.cdx.json"
    path.write_text(json.dumps(bom, indent=2, ensure_ascii=False) + "\n")
    print(f"sbom: {path.name}: {len(bom['components'])} components")
    return 0


if __name__ == "__main__":
    sys.exit(main())
