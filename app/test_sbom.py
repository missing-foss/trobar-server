# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The release SBOM (dev/sbom.py) and the vendored fragment it merges."""

import copy
import fnmatch
import hashlib
import importlib.util
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("sbom", ROOT / "dev" / "sbom.py")
assert _spec is not None and _spec.loader is not None
sbom = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sbom)

STATIC = ROOT / "app" / "static"


def _fragment() -> dict:
    return json.loads(sbom.FRAGMENT.read_text())


def _files(component: dict) -> dict[str, str]:
    """path -> sha256 for each file a fragment component names."""
    out = {}
    for p in component.get("properties", []):
        if p["name"] == "trobar:file":
            path, digest = p["value"].split(" sha256:")
            out[path] = digest
    return out


def _trivy_like(requirements: str) -> dict:
    """What `trivy fs --format cyclonedx` gives for a requirements file:
    a root, the file as an application, and one component per pin."""
    pins = sbom.pins(requirements)
    pkgs = [
        {"bom-ref": f"pkg:pypi/{n}@{v}", "type": "library", "name": n, "version": v, "purl": f"pkg:pypi/{n}@{v}"}
        for n, (v, _) in pins.items()
    ]
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.7",
        "metadata": {"component": {"bom-ref": "root", "type": "application", "name": "requirements.txt"}},
        "components": [{"bom-ref": "file", "type": "application", "name": "requirements.txt"}, *pkgs],
        "dependencies": [
            {"ref": "root", "dependsOn": ["file"]},
            {"ref": "file", "dependsOn": [p["bom-ref"] for p in pkgs]},
            *({"ref": p["bom-ref"], "dependsOn": []} for p in pkgs),
        ],
    }


REQS = """\
flask==3.1.3 \\
    --hash=sha256:%s \\
    --hash=sha256:%s
    # via -r requirements.in
Werkzeug==3.1.9 \\
    --hash=sha256:%s
""" % ("a" * 64, "b" * 64, "c" * 64)
DOCKERFILE = "FROM python:3.14-slim@sha256:%s\nWORKDIR /app\n" % ("d" * 64)
FRAGMENT = {"components": [{"bom-ref": "vendored:x", "type": "library", "name": "x", "version": "1.0"}]}


class AssembleTest(unittest.TestCase):
    def test_the_subject_is_the_server_and_each_pin_carries_its_hashes(self):
        bom = sbom.assemble(_trivy_like(REQS), REQS, FRAGMENT, DOCKERFILE, "9.9.9")
        self.assertEqual(("trobar-server", "9.9.9"), (bom["metadata"]["component"]["name"], bom["metadata"]["component"]["version"]))
        flask = next(c for c in bom["components"] if c["name"] == "flask")
        self.assertEqual(["a" * 64, "b" * 64], [h["content"] for h in flask["hashes"]])
        self.assertNotIn("requirements.txt", [c["name"] for c in bom["components"]])
        image = next(c for c in bom["components"] if c["type"] == "container")
        self.assertEqual("3.14-slim@sha256:" + "d" * 64, image["version"])
        root = bom["dependencies"][0]
        self.assertEqual("root", root["ref"])
        self.assertEqual({c["bom-ref"] for c in bom["components"]}, set(root["dependsOn"]))
        self.assertNotIn("file", [d["ref"] for d in bom["dependencies"]])

    def test_a_pin_trivy_missed_fails(self):
        trivy = _trivy_like(REQS)
        trivy["components"] = [c for c in trivy["components"] if c["name"] != "werkzeug"]
        self.assertEqual(2, len(trivy["components"]))
        with self.assertRaisesRegex(sbom.SbomError, "missing \\['werkzeug'\\]"):
            sbom.assemble(trivy, REQS, FRAGMENT, DOCKERFILE, "9.9.9")

    def test_a_package_that_is_not_pinned_fails(self):
        trivy = _trivy_like(REQS + "pytest==9.0.0 \\\n    --hash=sha256:%s\n" % ("e" * 64))
        with self.assertRaisesRegex(sbom.SbomError, "extra \\['pytest'\\]"):
            sbom.assemble(trivy, REQS, FRAGMENT, DOCKERFILE, "9.9.9")

    def test_a_requirement_with_no_exact_pin_fails(self):
        for line in ("pytest", "pytest>=9.0"):
            with self.subTest(line=line), self.assertRaisesRegex(sbom.SbomError, "not an exact pin: " + line):
                sbom.pins(REQS + line + "\n")

    def test_another_version_fails(self):
        trivy = _trivy_like(REQS.replace("flask==3.1.3", "flask==3.1.2"))
        with self.assertRaisesRegex(sbom.SbomError, "other version \\['flask'\\]"):
            sbom.assemble(trivy, REQS, FRAGMENT, DOCKERFILE, "9.9.9")

    def test_a_component_with_no_version_fails(self):
        fragment = copy.deepcopy(FRAGMENT)
        del fragment["components"][0]["version"]
        with self.assertRaisesRegex(sbom.SbomError, "no version: \\['x'\\]"):
            sbom.assemble(_trivy_like(REQS), REQS, fragment, DOCKERFILE, "9.9.9")

    def test_an_empty_fragment_fails(self):
        with self.assertRaisesRegex(sbom.SbomError, "fragment lists no components"):
            sbom.assemble(_trivy_like(REQS), REQS, {"components": []}, DOCKERFILE, "9.9.9")

    def test_a_base_image_not_pinned_by_digest_fails(self):
        with self.assertRaisesRegex(sbom.SbomError, "found 0"):
            sbom.assemble(_trivy_like(REQS), REQS, FRAGMENT, "FROM python:3.14-slim\n", "9.9.9")


# Every file under app/static that is not a third-party component, and why.
# A file that is neither named by the fragment nor matched here fails
# VendoredFragmentTest, whatever its shape, until someone says which it is.
NOT_COMPONENTS = {
    "app/static/css/app.css": "ours",
    "app/static/css/brand-themes.css": "ours",
    "app/static/css/fonts.css": "ours",
    "app/static/css/logo.css": "ours",
    "app/static/img/apple-touch-icon.png": "ours",
    "app/static/img/favicon*": "ours",
    "app/static/img/brand/lockup-*.svg": "ours, with Fredoka outlined (the font is listed)",
    "app/static/vendored.cdx.json": "this fragment",
    "app/static/css/tailwind.css": "built by CI from the tailwindcss component's pinned version",
    "app/static/fonts/*-OFL.txt": "the licence texts of the listed fonts",
}


def _not_a_component(path: str) -> str | None:
    """Why path is not a component, or None if NOT_COMPONENTS doesn't say."""
    return next((why for glob, why in NOT_COMPONENTS.items() if fnmatch.fnmatchcase(path, glob)), None)


def _unaccounted(static: Path, listed: set[str]) -> list[str]:
    """Files under static that are neither listed nor in NOT_COMPONENTS."""
    root = static.parent.parent
    files = sorted(str(p.relative_to(root)) for p in static.rglob("*") if p.is_file())
    return [f for f in files if f not in listed and _not_a_component(f) is None]


class VendoredFragmentTest(unittest.TestCase):
    """app/static/vendored.cdx.json against the files it describes."""

    def test_every_named_file_exists_with_the_hash_recorded(self):
        checked = 0
        for c in _fragment()["components"]:
            for path, digest in _files(c).items():
                with self.subTest(path=path):
                    self.assertEqual(digest, hashlib.sha256((ROOT / path).read_bytes()).hexdigest(),
                                     f"{path} changed: update its component in {sbom.FRAGMENT.name}")
                    checked += 1
        self.assertGreater(checked, 0)

    def test_every_file_under_static_is_accounted_for(self):
        listed = {p for c in _fragment()["components"] for p in _files(c)}
        self.assertEqual([], _unaccounted(STATIC, listed))

    def test_a_new_file_of_any_shape_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            static = Path(tmp) / "app" / "static"
            for name in ("css/app.css", "js/alpine-3.14.9.min.js", "img/badge_fdroid.png", "js/sortable.min.js"):
                (static / name).parent.mkdir(parents=True, exist_ok=True)
                (static / name).write_bytes(b"x")
            self.assertEqual(["app/static/img/badge_fdroid.png", "app/static/js/sortable.min.js"],
                             _unaccounted(static, {"app/static/js/alpine-3.14.9.min.js"}))

    def test_no_listed_file_is_also_called_ours(self):
        for c in _fragment()["components"]:
            for path in _files(c):
                with self.subTest(path=path):
                    self.assertIsNone(_not_a_component(path))

    def test_a_versioned_file_name_matches_its_component(self):
        for c in _fragment()["components"]:
            for path in _files(c):
                m = re.search(r"-(\d+(?:\.\d+)+)\.min\.js$", path)
                if m:
                    with self.subTest(path=path):
                        self.assertEqual(m.group(1), c["version"])

    def test_tailwind_is_the_version_ci_builds(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
        found = re.search(r"^\s*v=(\d+\.\d+\.\d+)\s*$\n\s*sha=", ci, re.MULTILINE)
        assert found, "no pinned Tailwind version in CI"
        pinned = found.group(1)
        tailwind = next(c for c in _fragment()["components"] if c["name"] == "tailwindcss")
        self.assertEqual(pinned, tailwind["version"])


TRIVY = shutil.which("trivy")


@unittest.skipUnless(TRIVY, "trivy is not on the PATH")
class RealTrivyTest(unittest.TestCase):
    """The whole script with the real Trivy, on the real files: the SBOM
    lists exactly the runtime pins, so it can report one missing."""

    def test_the_sbom_lists_the_runtime_pins_and_flask_among_them(self):
        pins = sbom.pins(sbom.REQUIREMENTS.read_text())
        self.assertIn("flask", pins)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(0, sbom.main([tmp, "--trivy", TRIVY]))
            out = next(Path(tmp).glob("trobar-server-*.cdx.json"))
            bom = json.loads(out.read_text())
        listed = {sbom.norm(c["name"]): c["version"] for c in bom["components"] if c.get("purl", "").startswith("pkg:pypi/")}
        self.assertEqual({n: v for n, (v, _) in pins.items()}, listed)
        self.assertEqual(pins["flask"][0], listed["flask"])
        self.assertEqual(len(pins) + len(_fragment()["components"]) + 1, len(bom["components"]))


if __name__ == "__main__":
    unittest.main()
