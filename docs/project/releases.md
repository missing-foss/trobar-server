<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Release Cycle & Versioning

Trobar is five components in five repositories, each **released
independently** with its own tag namespace:

| Component | Repo | Tag | Artifact |
|---|---|---|---|
| Server | [trobar-server](https://github.com/missing-foss/trobar-server) | `vX.Y.Z` | Docker image `ghcr.io/missing-foss/trobar-server` (linux/amd64 and linux/arm64), tagged `X.Y.Z`, `X.Y` and `latest`, signed, with a build provenance attestation; or build it from source |
| Android app | [trobar-android](https://github.com/missing-foss/trobar-android) | `vX.Y.Z` | Signed APK on the GitHub Release |
| Desktop app | [trobar-desktop](https://github.com/missing-foss/trobar-desktop) | `vX.Y.Z` | Linux / macOS / Windows builds on the GitHub Release |
| Garmin watch app | [trobar-garmin](https://github.com/missing-foss/trobar-garmin) | `vX.Y.Z` | On the [Connect IQ Store](https://apps.garmin.com/apps/2fd2b5a1-4320-47c0-9ab6-178426ebb966); also a `.prg` on the GitHub Release |
| Home Assistant integration | [trobar-ha](https://github.com/missing-foss/trobar-ha) | `vX.Y.Z` | Source only — install via [HACS custom repository](../reference/home-assistant.md#installation) (no signed/compiled artifact) |

Versions follow semantic-versioning intent: a **major** bump signals
substantial new capability or a compatibility watershed, **minor** adds
features, **patch** fixes. The five components' numbers are **not** kept in
lockstep — each moves at its own pace.

## Compatibility

The device sync API is backward-compatible within a major line, so a slightly
older client keeps working against a newer server. Update clients at your own
pace — see [Upgrading](../operations/upgrading.md).

## Getting releases

- **Server** — `docker compose pull && docker compose up -d`, with the
  reference `docker-compose.yaml`. Building from source instead:
  `git pull && docker compose up -d --build`, with `build: .` in place of
  `image:`. To check an image was built from this repository's release
  workflow: `gh attestation verify oci://ghcr.io/missing-foss/trobar-server:X.Y.Z --repo missing-foss/trobar-server`,
  or `cosign verify ghcr.io/missing-foss/trobar-server:X.Y.Z --certificate-oidc-issuer https://token.actions.githubusercontent.com --certificate-identity-regexp '^https://github.com/missing-foss/trobar-server/\.github/workflows/release\.yml@refs/tags/v'`.
  Each release also carries an SBOM, `trobar-server-X.Y.Z.cdx.json`, with
  a `SHA256SUMS` listing it. The SBOM lists what the release ships from
  others:
    - the Python packages, with the versions and hashes the image installs;
    - the web libraries, fonts and icons in the server's pages;
    - the Docker image's base, by digest.

  It doesn't list the Debian packages the image adds, such as ffmpeg: their
  versions are whatever Debian has when the image is built.
- **Android** — [Obtainium](https://github.com/ImranR98/Obtainium) auto-updates,
  or download the APK from Releases. APKs are signed with the maintainer's key;
  verify the certificate as described in the app's README.
- **Desktop** — download the platform build from Releases. Windows/macOS builds
  are currently unsigned.
- **Garmin** — install it from the [Connect IQ Store](https://apps.garmin.com/apps/2fd2b5a1-4320-47c0-9ab6-178426ebb966), which also
  brings the updates. The `.prg` from Releases can be copied over USB instead,
  but it's harder to pair: see the
  [Garmin client docs](../clients/garmin.md#without-the-store).
- **Home Assistant integration** — add as a HACS custom repository (not yet
  in the HACS default store) — see
  [Home Assistant Integration](../reference/home-assistant.md#installation)
  for the exact steps.
