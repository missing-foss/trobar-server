<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Troubleshooting

Sharp edges hit in real use, with what actually fixes them.

## Roon pairing

**The extension never shows up in Roon Settings -> Extensions.** Trobar and
the Core must see each other on the LAN (same L2 network or routed multicast
for discovery; a host-networked or macvlan container helps if your compose
network isolates UDP discovery). Check the container can reach the Core's
host/port at all.

**Pairing keeps flapping / drops as soon as it connects.** Roon allows one
connection per extension identity. If something else on your network runs a
second copy of Trobar (a test instance, an old container still running),
the two fight over the pairing and both lose. Stop the duplicate.

!!! warning "Never point two Trobar deployments at one Core"
    One Core supports one Trobar. Worth stating as a rule rather than only as
    a symptom, because flapping pairing doesn't look like a duplicate-instance
    problem — and both instances lose, so neither one works to tell you.

**Playlist tracks are "missing".** Playlist entries are matched against the
files in your library by artist/album/title tags. Tracks that only exist on
a streaming service (TIDAL/Qobuz inside Roon) are flagged and never synced —
that is by design; Trobar only handles files you have.

## `.nomedia` and MediaStore

!!! warning "It hides all synced audio, not just the artist pictures"
 The Android app's "Hide from gallery" toggle writes a `.nomedia` marker at
    the sync-folder root, and Android applies it **recursively to everything
    under it, audio included** — any app that discovers media through
    MediaStore (most galleries, some players) stops seeing the synced music.
    If your player went blank after enabling it, that is why: turn it off and
    let the device rescan.

Player apps that scan folders themselves (Poweramp in folder mode, most file
managers) are unaffected.

Some gallery apps also keep their own cache and need a force-close (or a
reboot) before they notice a rescan.

## Desktop app

**The Linux tarball won't start (`GLIBC_2.3x not found`).** The prebuilt
binary needs a distribution roughly as new as Ubuntu 24.04 (glibc 2.39).
On anything older, build from source — `flutter build linux` in `desktop/`.

**Files it says are "not managed by Trobar".** The post-sync sweep lists
files on the card that no synced track accounts for — typically leftovers
from a transcode-format change, but your own hand-copied files show up too.
"Keep" is always safe; Trobar never deletes anything unmarked on its own.

## Playlists on old players

Playlist files are written as UTF-8 `.m3u8`. A few very old DAP firmwares
only read `.m3u` (often in a legacy codepage) and may ignore them or mangle
accented names — if your player supports Rockbox, that reads `.m3u8` fine.

## Setup wizard

**The last step shows a fetch/network error.** Reload the page. Your setup is
saved and the library scan is running — the wizard disappears once you reload,
and you'll find the scan already in progress on the Library tab.

This happened on older versions because the wizard waited for the whole first
scan to finish before responding, which a reverse proxy would time out (nginx
defaults to a 60-second read timeout). The scan itself always completed; only
the reply was lost. The wizard now starts the scan in the background and hands
you straight to the library, and it recovers by itself if the request does fail.

## Library scanning

**A full/forced rescan is slow.** Every file's tags are re-read; over
network storage budget minutes per 10k tracks. Normal rescans are
incremental and cheap — forced ones only happen when you ask for one.

**Tracks show as "Unknown Artist/Album".** Tag-reading falls back to the
`Artist/Album/Track` folder convention when tags are missing or malformed;
files outside both conventions land in Unknown. Fix the tags and rescan —
the Library health panel counts these for you.

**A file is listed under "Files that couldn't be read or fingerprinted".**
The Library health panel gives fpcalc's reason for each one. A file that
couldn't be opened (permissions, a mount that was away) is tried again at
the next scan. One whose content is at fault (too short, no audio stream,
damaged) waits until the file changes or a full rescan, so replace it with a
good copy. A damaged file that still got a fingerprint from the part that
reads is listed below the others, with a *Fingerprinted* pill, and not
counted. A file leaves the list as soon as it reads.

The same list shows the files the scan itself couldn't read (an I/O error on
a network share, say) as *Couldn't read the file*, with the system's reason.
Such a file isn't added to the library until it reads, and a track it
already was stays as it was. Each scan tries it again; it leaves the list
once a scan reads it or no longer finds it.

A folder the scan can't open (permission denied on the folder, say) hides
every file inside it, so the list names the folder instead, as *Couldn't
read the folder*, with the system's reason; *The music folder* means the
scan couldn't open the music folder itself. The tracks already in such a
folder stay in the library. The folder leaves the list once a scan opens
it or no longer finds it.

## Building your own APK

The Android app is signed with the maintainer's key on Releases. If you
build your own, set `TROBAR_KEYSTORE`, `TROBAR_KEYSTORE_PASSWORD`,
`TROBAR_KEY_ALIAS` (defaults to `trobar`), and optionally
`TROBAR_KEY_PASSWORD` before `./gradlew assembleRelease`.

!!! danger "Keep using the same keystore forever"

    Android refuses to update an app whose signature changed, so switching
    keys means uninstall + re-pair on **every** device — there is no migration
    path for an app that's already installed. Back the keystore up somewhere
    you won't lose it, and don't put it in CI.

## The server answers nobody for a few minutes, then recovers

If the log says this, too many connections are open at once, and new ones wait
until some of them close:

```
total open connections reached the connection limit, no longer accepting new connections (498 open, 0 with a request under way; most from 172.18.0.2: 490)
```

Trobar accepts about 500 connections, and closes one left unused for 5 minutes.
"With a request under way" near 0 means the connections are idle: a program
opened them and never closed them. The addresses say where they come from.
Behind a reverse proxy, that is the proxy's address, and the proxy's own log
says which client is behind it. The line is logged at most once a minute.

If the program is one of Trobar's apps, open an issue with that line.

## "Database is locked" (HTTP 503)

Something kept the database's write lock for 30 seconds: anything else that
needed to save waited behind it, then gave up.

Trobar notices a long hold before it gets that far. In the server's log, a
warning names each write held 2 seconds or more: what held it (a background
task by its type and number, or a request by its method and route), for how
long, and how many statements it ran:

```
write lock held 12.4 s by job library_scan #418 (3 statement(s))
```

Holds of 10 seconds or more are also counted on **Status → Health**, under
**Slow saves**: how many, the longest, and what held it. The count covers up to
7 days and starts again when the server restarts.

When "database is locked" does happen, what follows depends on who was saving:

- **Someone using the web page**: it says **Not saved. Try again.**
- **An app**: it gets an error (HTTP 503).
- **A background task**: it is tried again by itself, twice. If that isn't
  enough, **Slow saves** says which run couldn't be saved.

The log says who held the lock at that moment:

```
database is locked in POST /api/basket; write lock held by job library_scan #418 for 30.1 s
```

A holder named "unlabelled" is code that saved outside a request or a task;
the function in brackets is where it began. Each of these is worth an issue,
with the log line. So is a hold that ends with "then its connection was
dropped without commit or close": what it saved was undone.

What happens outside the app is not seen. If you drive the SQLite database
yourself (scripts against `DATA_DIR/music-sync.db`), keep your transactions
short: the log then says the lock was held by no transaction of this process.
