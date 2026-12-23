<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Trobar — local dev environment

A one-command local stack for developing/testing Trobar, with **no external
accounts and no production dependencies**. It runs on **rootless Docker**, so
nothing needs root or the docker group.

## What you get

| Service | URL | Purpose |
|---|---|---|
| **trobar** | http://localhost:5000 | the app, in `local` auth mode |
| **navidrome** | http://localhost:4533 | Subsonic-API server (test the Subsonic provider) |
| **jellyfin** | http://localhost:8096 | Jellyfin (test the Jellyfin provider) |
| **lidarr** | http://localhost:8686 | Lidarr (test the "request missing albums" feature) |
| lastfm-mock | (internal) | fake Last.fm — Suggestions / similar-artists / auto-fit with no key |
| music-seed | (one-shot) | generates the test library, then exits |

The **test library** is generated on first `up`: a handful of invented artists
and albums (`dev/testlib.json`) rendered as real, tagged, silent FLACs with
embedded cover art — copyright-free, a few KB each. The same manifest drives the
Last.fm mock, so Suggestions and the similar-artists strip reference music that
actually exists locally.

## Run it

```bash
cd dev
docker compose up --build          # first run also builds images + seeds music
```

Then open **http://localhost:5000** and complete the first-run wizard:
1. create the admin account (username defaults to `admin`),
2. music path — leave it at `/music`,
3. provider — pick **Filesystem** (works immediately, no setup),
4. finish → it scans the test library.

Everything filesystem-based (browse, select, per-device sync state, cover
caching, storage-budget auto-fit) works right away. Suggestions and
similar-artists work too, via the mock — set a Last.fm username (any value) in
your profile; the mock ignores the key.

Stop with `docker compose down`. Wipe everything (including the seeded music and
all app data) with `docker compose down -v`.

## The showcase library (screenshots and demos)

`dev/testlib.json` is deliberately small: 5 artists and 6 albums with
solid-colour covers, which the e2e suite and the Last.fm mock rely on exactly.
For screenshots, or anything that should look like a lived-in library, there is
a second manifest, `dev/testlib-showcase.json`:

- 32 invented artists and 61 albums (546 tracks) across about a dozen genres,
  with `GENRE` tags, from 1968 to 2024. A quarter of the albums are MP3, the
  rest FLAC.
- Covers with a gradient, a shape and the title and artist set in type, drawn
  per album from a seed: deterministic, invented and copyright-free.
  Each artist gets a picture too (a gradient and their initials, as
  `artist.png` in their folder), which the Filesystem provider serves.
- Track lengths between about 2½ and 5½ minutes, so durations look real. They
  are silent, about 150 MB in all.
- Four `.m3u` playlists at the top of `/music`, which the Filesystem provider
  picks up.

Select it with `TESTLIB`, and give it its own compose project so its music
volume doesn't mix with the small library's:

```bash
cd dev
TESTLIB=testlib-showcase.json docker compose -p trobar-showcase up --build trobar
```

The first `up` takes a minute or two to generate the files. The Last.fm mock
reads the same manifest, so Suggestions and similar artists stay consistent
with it. Everything else in this file applies unchanged. Wipe it with
`docker compose -p trobar-showcase down -v`.

The README's demo loop is recorded from it: see
[`dev/demo-loop/README.md`](demo-loop/README.md).

## Testing the Subsonic / Jellyfin providers (optional)

These need a one-time account setup in each server, then wiring into Trobar's
**Administration** panel (Profil → Administration → Library source):

- **Navidrome (Subsonic):** open http://localhost:4533, create the admin user.
  In Trobar's admin panel choose **Subsonic**, URL `http://navidrome:4533`, and
  that username/password.
- **Jellyfin:** open http://localhost:8096, complete the setup wizard, add
  `/music` as a **Music** library, then Dashboard → API Keys → mint one. In
  Trobar choose **Jellyfin**, URL `http://jellyfin:8096`, that API key, and your
  Jellyfin username.

(Trobar reaches them by service name on the compose network — `navidrome` /
`jellyfin` — not `localhost`.)

### Changing the Jellyfin version

`jellyfin` is pinned to an explicit version in `dev/docker-compose.yaml` rather
than floating on `latest`, and moving that pin is not a routine bump.

Jellyfin 12.0's first boot **rewrites the existing database in place**. A manual
backup is the only way back, and a full library scan is needed afterwards.
Nothing prompts before it happens: starting a 12.x image against a
`jellyfin-config` volume that a 10.11 server wrote performs the migration on
startup, so a `docker compose pull` that quietly crosses the major is enough to
do it.

If it has already happened, remove Jellyfin's own two volumes and let it start
fresh — `docker compose down`, then
`docker volume rm trobar-dev_jellyfin-config trobar-dev_jellyfin-cache`, then
`docker compose up -d`. Those two are mounted by the `jellyfin` service and by
nothing else, so the seeded `music` library and Trobar's own data survive.
`docker compose down -v` also clears it but destroys every volume in the
project, including the seeded library — there is no reason to reach for it for
a fault confined to Jellyfin.

Either way Jellyfin comes back as a **new server** at its setup wizard, so the
API key Trobar has stored no longer works: mint a fresh one and re-wire the
provider connection.

To exercise another major, add a **second** service with its own
`jellyfin-config` / `jellyfin-cache` volumes and its own `${…_PORT:-…}` instead
of retagging this one. They are separate instances and each needs its own
first-run setup.

One trap when picking a tag: on the 12.x line the version a server reports is
not a tag you can pull. A server whose `/System/Info/Public` says `12.0.0` comes
from `jellyfin/jellyfin:12.0.20260908-012347` — `jellyfin/jellyfin:12.0.0` does
not resolve at all. Measurements are still labelled with the reported version,
so anyone reproducing one needs the date-stamped tag as well.

## Testing Lidarr album requests (optional)

Lidarr is an *acquisition* target, not a library source or a mirror — it's
never seeded from `/music`, and the whole point is requesting albums Trobar's
library doesn't have.

- Open http://localhost:8686, complete the setup wizard, then Settings →
  General → Security → mint an API key. Add a root folder (any writable
  path under `/config` works — Trobar's album requests are monitor-only, nothing
  actually needs to download).
- In Trobar's admin panel, connect **Lidarr** with URL `http://lidarr:8686`
  and that API key, click "Refresh options", then pick the root
  folder/quality profile/metadata profile you just created.
- On the Playlists tab, toggle "Request missing albums…" on a playlist with
  unresolved gaps that have album metadata (Subsonic/Jellyfin/Emby-sourced
  playlists — Roon/iTunes playlists never have album data on unresolved
  rows, so the button stays disabled there by design).

## Notes

- **Rootless Docker:** all volumes live under the running user's
  `~/.local/share/docker`; nothing touches a system Docker or a production stack.
- **Last.fm mock:** implements only the four methods the app calls
  (`user.getInfo`, `user.getTopAlbums`, `artist.getSimilar`,
  `user.getRecentTracks`). Point real Last.fm back by unsetting
  `LASTFM_API_BASE` on the `trobar` service. To test against *live* Last.fm,
  set a real `LASTFM_API_KEY` and remove the `LASTFM_API_BASE` override.
- **Regenerating the library:** edit `dev/testlib.json` (or the showcase
  manifest) and `docker compose up --build --force-recreate music-seed` (or
  `down -v` for a clean slate). The seeder is idempotent — it only writes files
  that don't exist, so a changed cover or track length needs `down -v`.
- The `trobar` image here is built with `AUTH_MODE=local` and
  `SESSION_COOKIE_SECURE=0` (plain-http dev); production uses the root
  `docker-compose.yaml` instead.

## Writing to the database

New code writes through `db.write()`. It commits when the block ends and rolls
back if the block raises. It holds the write lock for the whole block, so read
files and call servers before it, never inside it.

`dev/verify.sh` and CI run the unit tests through `dev/run_unittests.py`, which
fails when app code holds a write transaction across a file read, a network
connection, a subprocess or a sleep, writes on a second connection beside it,
or holds it for more than two seconds. A transaction that only reads is fine. Offences that predate the guard are listed in
`dev/write-guard-known.txt`. A new one fails the run, and so does a listed one
that no longer happens. To check one test file, use plain `python -m unittest`:
the runner's comparison only means something on the whole suite.

The guard can't see what a test has mocked, `os.stat`, or a connection a test
opened itself and passed in.
