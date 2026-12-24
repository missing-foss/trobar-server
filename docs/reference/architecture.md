<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Architecture & Sync Protocol

A short orientation for contributors. This is intentionally high-level; the code
is the authority.

## Server

Trobar's server is a **Flask** app backed by **SQLite**, served by the
[waitress](https://pypi.org/project/waitress/) WSGI server, packaged as a single
Docker image running as an unprivileged user. The main pieces live under `app/`:

- **Library providers** — the active library source is one of eight:
  `filesystem_client.py`, `roon_client.py`, `jellyfin_client.py`,
  `emby_client.py`, `plex_client.py`, `lms_client.py`, `subsonic_client.py` and
  `music_assistant_client.py`. The Jellyfin and Emby clients share most of
  their code in `mediabrowser_client.py`.
- **Other playlist sources** — a member's own account through `tidal_client.py`
  or `spotify_client.py`, and a public playlist by link through
  `ytmusic_client.py` or `spotify_public_client.py`. `tidal_shares.py` keeps a
  copy of one member's Tidal playlist in another member's Tidal account, on
  each playlist sync.
- **Library** — `scanner.py` (tag/folder scanning), `matching.py` (resolving
  playlist entries to local files).
- **Suggestions & history** — `suggestions.py`, `lastfm.py`, `listenbrainz.py`.
- **Playlists** — `playlist_sync.py`; mirrors in `mirror.py` (the `.m3u`
  folder) and `mirror_subsonic.py`, `mirror_jellyfin.py`, `mirror_emby.py`,
  `mirror_plex.py`, `mirror_music_assistant.py` (the Jellyfin and Emby sinks
  share `mirror_mediabrowser.py`, and `mirror_sinks.py` lists all six for
  the code that writes, deletes or toggles them); missing-album requests in
  `lidarr_requests.py` and `lidarr_client.py`.
- **Notifications** — `notifications.py` builds each person's list of what
  needs someone to act from the state that already records it (source health,
  failed jobs, linked accounts, devices' entries to review) each time it is
  asked; only dismissals are stored. Checks that ask an outside service keep
  their answer for five minutes, or until a setting changes. A background job is stuck when it has run
  for 30 minutes without reporting progress (`jobs.progress_at`), so every
  long job reports as it goes.
- **Images** — `covers.py`, `artist_images.py`, `audiodb_client.py`.
- **Sync/transcode** — `selection_store.py` (selections and the device state
  they add up to), `basket_store.py` (what's staged for devices before it's
  sent), `token_store.py` (device, pairing-code and integration tokens),
  `device_store.py` (devices: what each holds and is told to change, and
  where each track lands on it), `unresolved_store.py` (playlist entries that
  matched no library track), `autofit.py` (filling a device's storage budget
  with its owner's most-played albums), `sync_state.py` (re-exports all of
  these for one release), `transcode.py`.
- **Data** — `db.py`; schema migrations run at startup. They are numbered (`db.MIGRATIONS`), each runs once, and `PRAGMA user_version` records how many have run. A new schema change is a new function appended to that list, never an edit to one that has shipped.

## The device sync protocol

Devices authenticate with a per-device **Bearer token**. The client normally
gets it by redeeming a short pairing code (`POST /api/enrollment/redeem`; see
[Device tokens](../clients/index.md#device-tokens)), and the token isn't
shown. Two cases show it: **Add device** falls back to showing the raw token
when it can't create a pairing code, and **Older desktop app? Get a config
file instead** issues a new token for a desktop build that predates codes.
Sync is **server-driven**:

1. The client asks what it's missing (`GET /api/device/changes`); the server
   diffs the device's selections against what the device has acknowledged.
   The answer also carries `playlists`: one `.m3u8` per playlist selected for
   the device, listing only the tracks that are or will be on it, with the
   paths the device knows them by. A playlist with none of its tracks on the
   device is left out, which tells the client to delete its file. Beside
   it, `play_playlist` is the `filename` of the one playlist the device
   should play, chosen per device, or `null` to play everything on it, as
   before. It is also `null` when the chosen playlist has no file on the
   device. A client that does not play music ignores it.
2. The client downloads each track (`GET /api/device/file/<id>`), writing
   **atomically**, and **acknowledges** it with the real byte count written.
3. On each sync the client **verifies** that files the server believes are
   present still exist, and reports removals — the server stops re-queuing tracks
   the user chose to leave deleted.
4. The Android and desktop clients also upload the playlists a person made
   on the device (`POST /api/device/playlists`): every `.m3u`/`.m3u8` they
   find, except the ones Trobar wrote. Each becomes a playlist of the
   device's owner, and one missing from a later upload is removed. See
   [Playlists made on a device](../using/playlists.md#playlists-made-on-a-device).

Every route under `/api/device/` takes the device's Bearer token:

| Route | What it is for |
|---|---|
| `GET /api/device/info` | The device's own record as the server holds it (its name, limit and settings), so a client can show what was set in the web UI. `profile_markers` lists the folders a client looks for at the top of the card, for the player profiles. |
| `GET /api/device/changes` | What to download and delete, the playlist files, and `play_playlist` (step 1). `?playlist_profiles=hidizs` says the client writes that player profile's playlist format; a client that says nothing gets the standard `.m3u8` files, whatever the device's profile. A track in `to_download` that the device already holds under another name, after a format switch, carries that name as `replaces`: once the new file is written the old one is no longer Trobar's, and a client offers it for deletion rather than deleting it. `delivered_here` on each track says whether Trobar itself put the file at that path before, for this track or another. When it is false, a file found there may be the person's own, and a client leaves it rather than write over it. Each `downloaded` entry also names its `album` and `album_artist` (the track's artist when it has none), as the library shows them: a folder name on the device can differ. `gone` lists tracks the device holds whose files have left the library: never in `to_delete`, and still in `downloaded`, so a client that doesn't know `gone` keeps them. `unselected` lists, the same way, files the person copied to the device themselves that a selection covered and none does now: the client asks whether to keep them. With `?cover_size=N` (32 to 256) it also lists `covers`: up to 60 albums on the device, its playlists' albums first, then the most recently synced, each with a short `key`, the device's `track_ids` in it and a signed `url` for its cover. |
| `GET /api/device/file/<id>` | One track, transcoded on the fly when the device's format is set (step 2). |
| `POST /api/device/ack` | A track downloaded or removed, with the bytes written; ignored if the track's state changed since `changes` said so. Acking a `gone` or `unselected` track as removed is the device deleting it. A body without an integer `track_id`, a `status` of `downloaded` or `removed`, or with a `bytes_on_device` that is not a non-negative integer is a 400. |
| `POST /api/device/gone` | `{"keep": [track ids]}`: the device keeps its copies of these `gone` tracks as its own files, and the server forgets them. |
| `POST /api/device/unselected` | `{"keep": [track ids]}`: these `unselected` files are the person's again, and the server forgets them. A track selected again meanwhile is left alone. |
| `POST /api/device/missing-tracks` | Tracks the client found missing from disk: `redownload` queues them again, `exclude` stops them being queued again (step 3). A track whose file has left the library is never queued: it becomes `gone`, and excluding a `gone` track forgets it. An `unselected` file that is missing is forgotten, whichever list names it. |
| `POST /api/device/storage` | Free and total space of the device's storage, and the size of music in its folder that Trobar didn't put there. `found_markers` lists which of `profile_markers` the client found at the top of the card: the web page suggests the matching player profile, and never applies it by itself. |
| `POST /api/device/sync-completed` | A sync finished with no error. It adds one to a count for the whole server, which decides when administrators see the thank-you card, and keeps the time as the device's last finished sync: the device's card shows the later of that time and the device's last track received or removed. |
| `PATCH /api/device/limit` | The device sets its own storage limit, as the web UI can. |
| `PATCH /api/device/source-of-truth` | The device sets *Keep device content* (`"device"`) or not (`"server"`). |
| `PATCH /api/device/artist-images` | The device sets its own *Artist images*: `null` (off), `"small"` or `"full"`. A server without it answers `404`. |
| `POST /api/device/held` | The files a device holds that Trobar didn't put there, with their tags, sent before it downloads. A file that is a track the device is about to download, by its path or its tags, is marked downloaded at its own path, so it isn't downloaded beside itself. Nothing else is matched or changed. A file Trobar delivered to the device itself is never matched: after a format switch it is the old copy of a track that is pending under its new name. |
| `POST /api/device/manifest` | The paths the device already holds, after pairing again: matching tracks are marked downloaded instead of fetched again, and the rest are recorded as its unknown tracks. A client may add the tags it read from files (`tagged`): a file whose path matches nothing is then matched by artist, album, title and duration. The Android and desktop apps send it only then, after turning *Keep device content* on. |
| `GET /api/device/fingerprints` | The server's audio fingerprint for each track the device holds or will hold, paged, for the client's own record of where its files came from. |
| `POST /api/device/provenance` | That record sent back (track id, fingerprint, path), so a fresh server database can recognise the device's files by fingerprint. |
| `POST /api/device/plays` | Plays on the device, stored only if its owner keeps a play history. A play is a library `track_id`, or, from App API level 8, an `artist` and `title` (with an optional `album` and the playing app as `source`) for music another app played. One that matches a library track counts as that track; one that doesn't is forwarded to the services the owner chose and stays out of Trobar's own history and suggestions. From App API level 12 a play may carry `sent`, the services the phone already sent it to itself (`listenbrainz`, `maloja`, and from level 13 `lastfm`): the server does not forward it there. |
| `POST /api/device/playlists` | The playlists made on the device (step 4). |
| `GET /api/device/artist-image` | An artist's picture for the device's folders, `?size=small` for a downscaled one. |
| `GET /api/device/cover/<id>` | The album cover of a track offered to this device, `?size=` 32 to 256 pixels on its longer side, as JPEG and never enlarged; `404` when the album has none. For a device whose player shows only the covers the app sets, such as a Garmin watch, which can't send its token with an image request: so this route takes no token, only a **signed address** from the device's own `/api/device/changes` answer. An address works for one device, track and size, for 6 hours; anything else is `403`. |

Transcoding to MP3 happens **on the server**, on the fly at
`GET /api/device/file/<id>` for any device whose format is set — never cached
server-side; the clients (Android, desktop, and Garmin) never transcode —
Garmin is the most storage-constrained of the three, so this matters most
there. See [Devices & Storage → Transcoding](../using/devices.md#transcoding).

## Integration API

A third credential, alongside the browser session and the per-device Bearer
token above: an **admin-minted Bearer token** for external tools — Home
Assistant, Grafana, an uptime monitor, a shell script — that need
device/sync/server status, and the ability to trigger a library rescan,
without holding a browser session or posing as a device. Create one in
**Profile → Integrations** (admin-only, shown once like a device token;
only its hash is stored).

```
GET /api/integrations/devices
Authorization: Bearer <token>
```

Returns the same shape `GET /api/devices` does for the token's owner — every
device that owner can see (their own, plus anything pinned/delegated to
them; an admin's token sees every device, matching what an admin session
already sees — in practice every token, since only an admin can mint one),
including each device's `sync_status`. The same token also authenticates
`GET /api/integrations/server` and `POST /api/integrations/actions/scan`
 — one credential covers all three, never folded into the browser
session's own authentication, so it can't reach anything beyond this trio
regardless of what's added elsewhere later. What keeps the rescan action
safe is *who was allowed to mint the token*, not a separate read-only
credential type — see [Integration API](integration-api.md) for the full
reasoning. A wrong token backs off per IP, in its own bucket — never shared
with the login rate limiter, so a misconfigured integration polling with a
stale token can't lock out a real login attempt.

Full field-by-field reference (types, null semantics, rate-limit details)
and worked recipes for Home Assistant, Grafana, and shell monitors:
[Integration API](integration-api.md).

## App API

The per-device token above now opens a **second route group**,
`/api/app/*`, for the Android app's own screens — library browsing, the
basket, the Home dashboard — so that what a browser can do on the road can
be done from the phone. No new credential: the token the phone holds from
pairing is resolved to the device, then to the device's **owner**, and
every route acts as that account, with admin re-checked on every request.

What it can do is bounded by what the owner can do in a browser: stage to
their own and pinned devices, send the basket, read the selections and
devices they can see, read and narrowly write their own dashboard
preferences. What it cannot do is listed as deliberately as what it can —
no direct selection creation, no whole-profile write, no admin listings
(counts only). The sync protocol under `/api/device/*` is untouched and
stays its own contract; a breaking change under the App API prefix, or a
new section a client gates a whole screen on, bumps the `app_api` level
that `/api/device/info` advertises, which is what a client checks — never
the server version.

Full route-by-route reference, the compatibility rule, and the shapes the
two prefixes share and do not share: [App API](app-api.md).

## Database-loss recovery

A device can upload its **manifest** and the server re-matches it against the
library, rebuilding sync state — so a lost server database doesn't force a
from-scratch re-sync. This underpins the [backup](../operations/backups.md)
story.

Manifest matching is **path-based** first: it works while the device's folder
layout still matches what the server would compute today. A file whose path
matches nothing can still be matched by its **tags**, when the client sends
them: the same artist (or album artist), album and title, compared without
case or extra spaces, and a duration within two seconds. Tags that fit two
library tracks, or a file with no duration, match nothing, and a track the
device already holds is never matched to a second file. A file matched by its
tags stays where it is: the server names it by its own path from then on.
Every file the manifest matches, by its path or its tags, is marked as the
person's own (`device_track_state.own_file`): a path where Trobar would put a
track doesn't say Trobar put it there. A track Trobar has delivered to the
device (its row names a delivered file, or is downloaded, and isn't the
person's) stays Trobar's when a manifest names it again. Such a file is
never named in a deletion, nor listed as gone.

What happens when no selection requires its track depends on whether one ever
did, which `device_track_state.own_coverage` records:

- **A selection covered it, and none does now:** the track stays
  `downloaded`, and `changes` lists it under `unselected` until the device
  answers or a selection covers it again.
- **No selection ever covered it, or its track left the library:** the server
  forgets the track, and the file stays.
- **The device's source of truth is the device:** nothing changes and nothing
  is asked.

When the device should have the track in another format than the person's
file, Trobar's version is written beside it and names it in `replaces`. The
file the device then acknowledges is Trobar's.

Track **provenance** (below) is the sturdier identity that backs it up.

## Track provenance

Alongside the audio, the server hands each device the **fingerprint it computed
for that track** — an acoustic fingerprint of the source audio — and the client
stores it in a small local database next to the file it wrote. That record says
*"this file came from Trobar, and here is the identity the server itself gave
it."*

**Clients never compute fingerprints.** They only store what the server sends.
That is deliberate: a watch has no audio-decode path at all, and on a phone
decoding a whole library would be a real battery cost. The expensive half stays
on the server, which is already reading the audio anyway.

Two things this makes possible:

- Tracks Trobar itself put on a device stop being reported back as
  *unknown* just because the client's naming changed between versions — the
  device can prove where they came from instead of the server inferring it
  from a path.
- After a database loss, a device can hand its provenance records back and the
  server re-identifies the files **by audio** rather than by filename, so the
  match survives a library reorganisation or a re-tagging that path matching
  would miss.

Fingerprints are computed as devices sync (never on the request path — it's real
audio decoding, done in the background) so they fill in progressively; a client
polls for the ones not ready yet. The fingerprint shipped is always the
**source** file's, even to a device holding a transcoded copy, because that is
the form the server can re-derive from its own library when re-identifying.

Requires no AcoustID key — computing a fingerprint is entirely local. A key only
matters for the separate [ISRC lookup](../administration.md) feature.

### Handing it back

A device can push its provenance records back to the server, which then works
out which library track each one is **by matching audio fingerprints**, not
filenames.

That is the difference that matters. Manifest matching compares the file's name
against a name the server recomputes from the track's tags, track number and
format — so re-tagging an album, or a change in how a client names files, makes
Trobar stop recognising files it wrote itself. Fingerprints don't care: the audio
is the same audio.

So the two problems this fixes:

- Tracks listed as *unknown, please adopt* despite Trobar having put them there
  are recognised again, and quietly stop being flagged.
- After a database loss, sync state is rebuilt from what devices actually hold —
  surviving a library reorganisation or a re-tag that filename matching couldn't.

**A pushed fingerprint is treated as a hint, never as proof.** The server uses it
only to find a candidate track, then re-reads that file and fingerprints it again
before believing anything. A client can't talk the server into associating a
track by asserting it.

**Nor is it proof that a file arrived.** A device is given the fingerprints of
the tracks it hasn't downloaded yet too, and sends those back with the others. A
track waiting for its download stays waiting, unless the device itself had listed
a file at that path.

Matching runs as a background job, not during the push, because verifying each
record means decoding audio. It works in batches and continues on each following
sync, so a large recovery drains steadily without the client having to manage it.
Progress and any failures appear under
[Status → Background tasks](../administration.md#status).
