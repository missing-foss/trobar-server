<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Devices & Storage

Each user manages their own devices on the **Devices** tab, the last one in
the main navigation. An admin sees every device there; someone with
[delegated management](delegation.md) also
sees the devices they have pinned, under **Available delegated devices** →
**+ Add to my list**. **+ Add device** creates one and shows a pairing code
for its app — see [Clients overview](../clients/index.md#device-tokens).

Each device's card shows its type, when it was last seen and its sync state,
with these actions:

- **Edit** — its name, type, icon, transcode format, artist pictures and
  playlist format (see [Playlists → Players that want their own playlist
  format](playlists.md#players-that-want-their-own-playlist-format)).
- **Re-pair in app** — a new pairing code for this same device, keeping its
  selections and settings (a reinstalled app, a reformatted card).
- **Replaces a device…** — see [Replacing a device](#replacing-a-device) below.
- **Delete** — removes the device after asking: its token stops working at
  once, and its selections stay but no longer go to it.

## Per-device options

- **Type** — phone, tablet, smartwatch, dedicated audio player (DAP),
  removable storage, or local folder. It decides how the device pairs: a
  phone, tablet or watch with its app, the others with the
  [desktop app](../clients/desktop.md). The optional **icon** is only a
  picture.
- **Storage limit** — a cap in GB on the device's **music folder**, not on
  Trobar's own share of it. The usage bar counts what is **actually** on the
  device (real reported sizes, including transcoded ones), and music that was
  already in that folder before Trobar ever synced to it counts too — it
  appears as a separate grey slice, and Trobar fills only the space left over.
  Tracks you copied by hand that are also in your library are in that slice,
  and auto-fit leaves room for them too.
  What Trobar still has to send is said apart, as **still to send**.

    That last part needs the app to have told the server what else is in the
    folder, which it does on sync. Until it has, the panel says so rather than
    drawing an empty folder: a device that has never reported cannot be
    distinguished from an empty one otherwise, and only one of those means the
    limit is being enforced against everything there. An older app that never
    reports it keeps the previous behaviour — the limit applies to Trobar's
    own files alone.
- **Auto-fit** — optionally fills the device with the owner's most-played
  albums, whole albums at a time, frozen until refreshed. It ranks by every
  listening history source the owner has (Last.fm, ListenBrainz, Maloja, and
  plays kept from their devices); an album counts once, at its highest count
  in any of them. When one of them doesn't answer, a refresh keeps what the
  device has rather than ranking from the others, and when Last.fm refuses
  the key, the card says whose key it was. A
  compilation ranked under "Various Artists" (its album artist) is
  fitted whole; one ranked under a single performer fits that performer's
  tracks on it. An album you copied there yourself
  needs no more room, so auto-fit can pick it on a full device. A **fill
  percentage** (default 100%, i.e. fill it all) caps auto-fit's own share of
  the device's storage limit, leaving headroom for podcasts, audiobooks,
  photos, or just breathing room — it's a percentage of the storage limit
  itself, not of whatever's left after your manual selections, so adding a
  manual selection later doesn't quietly move the reserved space. Dragging the
  slider shows a live, approximate GB and track-count estimate before you
  commit — approximate because auto-fit packs whole albums (the real result
  lands under the target, not on it) and the track count is an average over
  your library, not the exact ranked pick a refresh would make.
- **Transcode format** — Originals (default) or MP3 320/256/192/128 kbit/s,
  available for every device type. Changing it triggers a **confirmed full
  re-sync** under the new file names.
- **Artist pictures** — off (default), small (~512px, downscaled by the server —
  good for DAP screens and card space), or full size. Clients write an
 `artist.jpg` into each artist folder on the device, never overwriting one you
  placed yourself.
- **Keep device content** — when on, the server never removes tracks from the
  device, so what is on it survives even a lost server database; it still
  adds what you select. The Android and desktop apps turn it on themselves
  when they are paired on a device that already holds music, and send the
  server the list of files there. Files that match no track in the library
  then show on the card as **on device, not in library** (added by hand, or
  kept after leaving the library), with the file's name when there is only one. Click that note to review them; **Adopt**
  marks one as the device's own, so it stops being counted. Switching it off
  asks first and says how many tracks on the device no selection includes:
  those are removed from it at its next sync. The files that were on the
  device when it was paired, and that the server recognised as library
  tracks, aren't among them: Trobar didn't put them there, so they stay on
  the device. The server stops tracking those no selection ever included;
  for the others, see the next point. That holds whether it
  recognised them by their folder and file name or by their tags. A device
  paired again after losing its `.trobar` folder keeps the files Trobar had
  put there before, for the same reason: clearing them is then up to you.
  On a device paired before this version, files recognised by their folder
  and file name are still removed.
- **Music you copied by hand** — a file you put on the device yourself, and
  that Trobar recognised as a track you selected, counts as synced and works
  in playlists. When no selection includes it any more, Trobar never deletes
  it on its own: the server tells the device's app, so that it can ask you
  whether to keep the file or delete it. An app that doesn't ask yet keeps
  it. Files that no selection ever included are left alone, and nothing is
  asked while **Keep device content** is on. If you change the device's
  format, Trobar's version goes beside your file, and your file is only
  offered for deletion.
- **When a file leaves the library** — if a track's file disappears from
  the music folder while a device holds it, Trobar does not delete it from
  the device. The device is told the track is **no longer on the server**,
  and the device keeps its copy until someone decides there: an app that
  shows this offers to keep the file as the device's own (Trobar then
  forgets it and never syncs or deletes it again) or to delete it. A device
  whose app doesn't show it yet, such as a watch, simply keeps the file. If
  the file comes back to the library, the device's copy counts as synced
  again. Unselecting the track's artist, album or playlist still removes
  it from the device, as for any other track. While a device holds such
  tracks, its card shows **N no longer on the server**: click it to see
  their names on the device. The list is read-only, since the choice is
  made on the device.
- **Play** (watches only) — what the watch plays: **Everything**, every
  playlist on it as one queue followed by the rest of its music, or one of
  the playlists selected for it. It shows once at least one playlist is
  selected for the watch, and goes back to Everything if that playlist is
  unselected.

**On the device**, music lands as `Album artist/Album/NN - Title.ext` (with
`CDn-` before the number on an album whose tags say it has several discs;
disc 1 of a single-disc album has no prefix): a compilation goes under
**Various Artists**, and a guest track sits with the rest of its album. A
track already on a device keeps the name it was delivered under, so changing
how files are named never moves or re-downloads what a device already holds.

Storage budgets stay honest either way: the server counts the real transcoded
sizes reported by clients, and estimates MP3 sizes from track durations for
not-yet-synced music.

## Replacing a device

**"Replaces a device…"** on a device reassigns everything an old device held —
synced tracks, selections, settings and the playlists made on it
([Playlists made on a device](playlists.md#playlists-made-on-a-device)) —
onto it, then deletes the old device. Pair the replacement first, then use this action on it and pick the
device it's taking over from. See
[Device loss, replacement & migration](device-recovery.md#client-replaced-server-intact)
for the full picture, including what happens across device types and who's
allowed to do it.

## Transcoding

When a device's format is MP3 320/256/192/128 kbit/s, the **server** transcodes
on demand for **every** device type — Android and desktop alike. At
`GET /api/device/file/<id>`, when the format is set and the source is lossless
(FLAC, WAV, AIFF, WavPack, Monkey's Audio, or ALAC in an `.m4a`; see
[Supported formats](library-selections.md#supported-formats)), or an Opus file,
the track is
transcoded to a temporary file server-side,
streamed once the transcode finishes, then deleted — nothing is
*persistently* cached, and the client just downloads whatever it's served.
The stream can't be range-resumed — if the connection drops the client
restarts that one track on its next sync. (The desktop client ships no
ffmpeg and does no transcoding of its own.)

Two admin settings bound the server's CPU cost (both take effect on the next
request, no restart):

- **Concurrent transcodes** — how many tracks may transcode at once (default 1).
  Requests beyond the limit wait for a slot rather than being rejected.
- **Encoder priority (nice level, 0–19)** — the `nice` level ffmpeg runs at
  (default 10); higher means lower priority, so transcoding backs off under load
  rather than competing with everything else running alongside Trobar.

Already-lossy files are copied as-is, never re-encoded.

## Monitoring devices externally

Everything on this page — per-device storage, sync status, transcode
settings — is also available read-only via a per-user API token, for
building a Home Assistant dashboard, a Grafana panel, or an uptime check
without opening the web UI. See [Integration API](../reference/integration-api.md).
