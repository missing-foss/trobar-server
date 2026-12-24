<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Playlists

Playlists come from your active library provider (Roon / Jellyfin / Emby /
Plex / LMS / Subsonic) and from each member's personal [Tidal](../providers/tidal.md) /
[Spotify](../providers/spotify.md) accounts, merged into one pool. Filesystem
alone has no provider playlists — see
[Providers overview](../providers/index.md). Any household member can also
paste the link to a public
[YouTube Music](../providers/youtube-music.md),
[Spotify](../providers/spotify-links.md) or
[Tidal](../providers/tidal-links.md) playlist, with no account of their own.

Two local sources merge in on top of that, whichever provider is active:
`.m3u`/`.m3u8` files under your music folder (always), and, when an admin
configures them, an [extra playlist folder](../providers/filesystem.md#playlists-your-player-keeps-somewhere-else)
outside it or an exported [iTunes/Apple Music](../providers/itunes.md)
library.

Trobar reads all of these in a **playlist sync**, which is also when it
updates mirrors, re-fetches linked playlists and asks Lidarr for missing
albums. A playlist sync runs:

- when someone presses **Refresh playlists**, or a phone asks for one;
- when an admin switches the library source;
- after a library scan that added, changed or removed tracks, so new files
  reach playlists, devices and mirrors without waiting;
- on a schedule: every 6 hours on a new install, measured from when the
  previous sync finished. An install upgraded from a version without the
  schedule keeps it off until an admin sets an interval.

Both automatic ones are set under **Administration → Configuration →
Automatic playlist sync**: an interval of 0 turns the schedule off, and
unticking **Sync playlists after each library scan** (ticked by default)
turns off the sync after a scan.

## A playlist's page

A playlist's name in the list opens its page; **Back to playlists** returns.
The page shows:

- **Where it comes from:** its source (the player's name for one made on a
  player), its owner when that isn't you, and,
  for a playlist another service keeps (Tidal, Plex and the like), that it
  is read-only here because its content follows that service. Below, how
  many of its tracks are in the library.
- **Its actions:** the same as its Actions menu in the list, with the same
  rules. **Edit** and **Download…** go back to the list and open there.
- **Its tracks**, in order, with artist, album and length. A track that
  isn't in the library is greyed and says **not in the library**. When a
  playlist file gives no artist, Trobar shows the one the track's folders name
  (Artist/Album/Track in the music folder), or **unknown artist**.
- **Where it syncs:** each device it is selected for that you can see, with
  **on the device** or how many tracks are still to go. **Remove from this
  device** is on the devices where the selection is yours; Trobar asks
  first, saying how many tracks it deletes at the device's next sync. A
  device where someone else selected it names them instead. **Add to a
  device…** opens the usual device picker.

## Sorting the list

**Sort**, in the Playlists toolbar, orders the list four ways:

- **Availability** (the default): the most of their tracks available locally first.
- **Most tracks**: the longest playlists first.
- **Newest in Trobar**: the playlists Trobar imported or created most recently
  first. That is when Trobar first saw a playlist, not when it last changed at
  its source, which Trobar doesn't record. A playlist deleted at its source and
  imported again counts as new.
- **Name**: alphabetical, A to Z, ignoring case.

The arrow beside **Sort** shows the direction: **↓** descending, **↑**
ascending. Click it to reverse the order. Choosing a sort starts in the
direction above. Playlists that tie are listed by name, A to Z, in either
direction. Each browser remembers its own choice and direction.
The phone app offers the same four orders.

## How they sync

Select a playlist for a device like any other selection. It lands on the device
as an ordered **`.m3u8`** file at the sync-folder root — same name and order as
the source, listing only the tracks that are **actually on the device**. Entries
that resolve to files you don't have are skipped (Trobar only syncs files you
have).

When a playlist changes, devices that select it follow on their next sync:
they get the tracks it gained and drop the ones it lost, unless another
selection still needs them. That applies to a playlist sync that finds it
changed, an edit to a playlist made in Trobar, and a match you **Accept**
in its unresolved tracks.

`.m3u8` is UTF-8; Poweramp and most player apps read it directly. A few very old
DAP firmwares only read legacy `.m3u` — see
[Troubleshooting → Playlists on old players](../troubleshooting.md#playlists-on-old-players).

### Players that want their own playlist format

Some players list only playlists written in their own place and format. A
Hidizs player, for one, reads `.m3u` files from a `playlist_data` folder on
the card and doesn't show `.m3u8` files at the card root. For such a device,
set its playlists to the player's format: on the **Devices** tab, **Edit** the
device and choose **Playlists: Hidizs (playlist_data folder)**. Its card
shows a **Hidizs playlists** badge from then on.

- **The suggestion.** When the desktop app syncs a card that has a
  `playlist_data` folder, the device's card on the Devices tab says **This
  card is in a Hidizs player** and offers **Write playlists for the Hidizs**
  or **Keep the standard format**. Nothing changes until you choose.
- **Only the desktop app writes it.** The Android app, and desktop apps from
  before this setting, keep writing the standard `.m3u8` at the root.
- **Your own files are safe.** The player's format has no room for Trobar's
  marker line, so the desktop app keeps a record on the card (in `.trobar/`)
  of the playlist files it wrote. It replaces or removes such a file only
  while it is still exactly what Trobar wrote. One you edit on the player
  becomes yours: it isn't overwritten or removed. While that playlist is
  still sent to the device, Trobar doesn't take your edited copy in; once it
  is no longer sent, the file comes back like any playlist made on a device
  (below). A file of yours that Trobar didn't write is never touched, even
  under the same name.
- **Going back.** Choose **Playlists: standard (.m3u8 at the card root)**:
  on the next sync the desktop app removes the files it wrote in
  `playlist_data` (those you haven't edited) and writes the `.m3u8` files
  again.

## Playlists made on a device

A playlist someone makes on a device, such as a DAP with an SD card or the
phone's own player, comes back into Trobar on the device's next sync. It
becomes a playlist of the device's owner, and from there it can be mirrored
anywhere that person's playlists go (Kodi, Jellyfin and the other sinks), as a
backup and so it's visible everywhere.

- **What's read.** The Android and desktop apps read every `.m3u` and `.m3u8`
  file in the sync folder, in any subfolder, except Trobar's own: the
  playlists Trobar sends to the device, which carry its marker line. Each
  file is sent to the server on every sync, together with the rest. In the
  playlist list, it shows the device's icon, with "From <device>" as its
  tooltip.
- **How entries are matched.** Players write entries relative to the playlist
  file, relative to the sync folder, or as full paths from their own storage
  (`/mnt/sdcard/…`). All three work for tracks Trobar put on the device. An
  entry that matches nothing in your library lands in the device's
  **unknown tracks**, like any other file on it Trobar didn't put there.
- **Private to start with**, like any playlist that has an owner. Share it
  with the usual toggle.
- **The device's copy wins.** It's the source: every sync rewrites the
  playlist's mirrors from it. An edit made in a mirror (in Kodi, in Jellyfin)
  is overwritten, as it is for every mirrored playlist.
- **Removing it** from the device removes it from Trobar on the next sync,
  along with its mirrors; devices it was sent to are told. Deleting the
  device in Trobar removes its playlists the same way. **Replacing** the
  device moves them to the new one.
- **Limits.** One sync sends at most 1000 playlists, of at most 20000
  entries each. Past that, the server refuses the whole upload: nothing is
  lost, but that device's playlists stop updating, and its sync shows the
  error, until it's back under the limits.
- **A playlist of yours is never overwritten.** If one of your files has the
  same name as a playlist Trobar sends to that device, yours stays and
  Trobar's isn't written there. Yours isn't read into Trobar either, since
  that name is Trobar's on that device; rename one of the two.

## Rule playlists

A rule playlist is filled by a rule, not from a provider: from your library,
or from your listening history (below). **New rule playlist…** on the
Playlists tab opens a dialog. With **Fill from** set to **My library**, you
combine conditions on year, file type, lossless, when a track was added, artist, album
and length, with one level of "any of" or "all of" groups. Pick an order and,
if you want one, a limit. The dialog shows how many tracks the rule would hold
as you edit it.

The playlist fills when you save it, and again on every playlist sync (a
history rule at most once a day). Its
owner or an admin changes it with **Edit rule…** in its Actions menu; its
tracks can't be edited by hand, because the next sync would undo that. Like a
playlist made in Trobar, it starts private to you, and devices and mirrors treat
it like any other playlist. The Shuffled order stays the same from one sync to
the next.

### From your listening history

With **Fill from** set to **My listening history**, the playlist holds the
tracks of your library that you played, counted by the listening history
accounts on your **Profile**: Last.fm, ListenBrainz, Maloja or Koito (see
[Suggestions](suggestions.md#reading-and-sending-listening-history)). Pick one
of three rules and a period of 30 days, 90 days, 6 months or a year:

- **Most played:** the tracks you played most in that period, most played
  first.
- **Forgotten favourites:** tracks you played before that period and not
  once during it, the ones you played most first. With ListenBrainz,
  "during" reads every listen of the period, and "before" is your all-time
  top 1,000 as ListenBrainz last computed it, which can be some weeks old:
  a track you first played since then isn't in it. With Last.fm, "before"
  counts your 1,000 most played tracks, and "during" reads every play of the
  period, so a track you played even once in it is never called forgotten.
  When Last.fm or ListenBrainz has more plays in the period than Trobar
  reads, about 200,000, the dialog says so and a saved playlist keeps its
  tracks.
- **Played lately, not yet on a device:** the tracks you played most in that
  period, left out when something else already puts them on the device you
  pick, one of your own: an album, an artist or another playlist selected
  for it. Select this playlist for the same device and what you have been
  playing elsewhere arrives on it. A track this playlist put there stays
  while it is in the period. Once it isn't, it leaves the playlist, and the
  device too unless something else still puts it there. Without a device of
  your own the choice is greyed out; if the device is removed, the playlist
  keeps its tracks and editing it asks for another.

The history is always the playlist owner's, whoever edits the rule. When you
have more than one account, a track counts once, with the highest of its
counts, never their sum. Tracks that aren't in your library are left out, and
the limit keeps the most played. Maloja and Koito count exactly the days of
the period, and so does ListenBrainz, counted from your listens of those
days. For **Most played** and **Played lately**, Last.fm answers with its own
month, three months, six months or year, and counts only your 1,000 most
played tracks of it; with ListenBrainz, the 1,000 most played of the period
count too.

Without any listening history account, the dialog points you to your Profile
and the playlist can't be saved. It fills when you save it and is refilled at
most once a day after that. If a service doesn't answer, the playlist keeps
the tracks it had until the next refill that works. If Last.fm refuses the
API key, the dialog says whose key it was, greys out the rules and can't
save until that is fixed; a saved playlist keeps its tracks.

## Ownership & sharing

A playlist has an owner — and a sharing toggle — when it arrives through
something personal to one household member: **your own personally-linked
streaming account** (Tidal or Spotify), or a Trobar user an admin has mapped
to their own account on the active provider (Roon profile, or a Jellyfin/Emby
login — Administration > Configuration), or your own account on the
household's [Jellyfin](../providers/jellyfin.md#members-own-playlists),
[Plex](../providers/plex.md#members-own-playlists) or
[Navidrome](../providers/subsonic.md#members-own-playlists-navidrome), given on
Profile. Everything else — the household's
single configured provider account's own listing, and anything discovered
from the filesystem — has no owner and is always visible to the whole
household; there's no toggle to show for it, unless an admin
[says whose it is](#giving-a-playlist-to-a-member).

For a playlist that *does* have an owner, sharing is **opt-in, not opt-out**:
new ones default to **Private**, visible only to you and the admin. This is
deliberate — the alternative publishes whatever you (or whoever's account was
just mapped) had linked, private streaming-service playlists included, to
everyone in the household before you've had a chance to notice or object.
Click the pill to make yours **Shared** once you're ready for the rest of the
household to see and sync it. Enforcement is real, not just a hidden row: a
household member can't sync a private playlist even by targeting it directly,
not only by browsing to it. A playlist that already existed before this
default changed keeps whatever sharing state it already had — this only
applies going forward, and to an ownership change (e.g. a mapping reassigned
to a different household member).

### Giving a playlist to a member

On a server with two accounts or more, an admin sees **No owner** on each
playlist whose source doesn't name a member as its owner. Clicking it asks
whose it is:

- **a member**: the playlist becomes theirs at once, private until they share
  it. It leaves the devices that only have it through another member's
  selection, at their next sync; an admin's selections stay. The dialog names
  those devices' owners first;
- **Everyone**: every account sees it, as before.

Later syncs keep the choice. **Set the owner…** in the playlist's Actions
changes it, or gives the playlist back to everyone. If its source later names
a member as the owner, that member comes first. A playlist that is private to
someone else on Navidrome can't be given.

A mirror copy follows the new owner at the next playlist sync.

### Checking what you share

Older versions of Trobar shared playlists by default, and nothing recorded
which ones their owner had chosen to share. So once a server has two accounts
or more, the bell tells each owner how many of their playlists from before
this check the other accounts can still see. The notice opens **Your shared
playlists**:

- it lists every playlist you share, and names the members whose devices have
  it;
- each pill turns one playlist private, and **Make all private** turns all of
  them. A playlist made private leaves other members' devices at their next
  sync, except an admin's;
- **Keep them shared**, or dismissing the notice, ends it for good.

The same list opens from **Review…** on the Playlists page, as long as you
share at least one playlist.

!!! note "Private means private from your housemates, not from the admin"
    The admin can see and sync every playlist regardless of its sharing
    setting — the same "admin is fully trusted" position that applies
    throughout Trobar (see [Security & Threat Model](../operations/security.md)).

### The "shared by *name*" badge is a different thing

A flat, non-clickable label — attribution, not a privacy control, and
unrelated to the Shared/Private pill above. It can appear on a **Roon** or
**Music Assistant** playlist when the same playlist is *also* reachable through
another household member's directly-linked Tidal or Spotify account (their
"golden-source" copy):

- If you can already see their linked-account copy (it's shared, or you're
  the owner, or you're admin), the Roon or Music Assistant duplicate is hidden
  entirely — you just see their copy instead.
- If you can't, you keep seeing the library's row, labelled **"shared by
  *name*"** so its origin is clear.

That badge means *"this reaches you via the household's shared library
connection, and originates with *name*'s linked account"* — not *"*name*
shared this playlist with you"*. The library's copy itself has no owner and is
never gated by the sharing toggle, regardless of the badge.

Music Assistant says which service and playlist each of its playlists came
from, so those are matched exactly. Roon doesn't, so its playlists are matched
by title and shared tracks.

### A member's own streaming account in Music Assistant

Music Assistant can hold several people's streaming accounts, and each
account brings its own playlists, its favourites among them. By default
they're everyone's. An admin can give an account to its member in
**Administration → Configuration**, under Music Assistant's **Streaming
accounts**. From the next sync, the playlists that come from that account
alone belong to that member and are private to them; they can share any of
them again from its row. A playlist that more than one account carries stays
everyone's.

Making them private takes them off other members' devices, as un-sharing
does. Before saving, Administration says how many playlists change and whose
device selections go. Setting the account back to **Everyone** makes its
playlists visible to all again, but doesn't bring back removed selections.

A streaming account's favourites list shows what that service returns: an
empty one means the account has no favourited tracks there.

## Mirroring

A playlist can be mirrored to a local folder, a Subsonic/Navidrome server, a
Jellyfin server, an Emby server, Music Assistant or a Plex server. Six
independent mirror sinks are available on any playlist you can see,
each updated on every playlist sync: as more of the
playlist's tracks show up in your library, the mirror grows to include them,
always listing exactly the currently-resolved subset in the original order.
Enabling one has no effect on the others — mirror to any combination.

One exception: a playlist from a linked **Spotify** account can be mirrored
only if that account made it. Spotify's terms allow copying only your own
playlists to another service, so a playlist you follow there, or one
someone else made and shares with you, can't be mirrored, and the picker
says so. A mirror of such a playlist that was already on is switched off at
the next playlist sync and its copies are deleted; the bell tells the
playlist's owner once.

A single **"Mirror…"** button on the playlist row opens a picker listing
only the sinks an admin has actually configured — nothing to pick from an
unconfigured target. A sink already mirroring shows greyed with a
checkmark; clicking it again turns it off. Once a sink is on, its icon
appears next to the playlist's title (a hand holding that sink's logo,
distinct from the plain provider icon that marks where the playlist came
*from*); the icon turns red and its tooltip names the problem if that
sink's last write failed — the picker itself, and **Administration >
Playlist mirrors**, have the full detail.

- **Filesystem** writes a Trobar-managed `.m3u` file in a folder the admin
  configures separately (a distinct, writable mount — never your read-only
  music library), in the playlist owner's own subfolder:
  `<user>/music/`, or `_shared/music/` for a playlist nobody owns. Each
  Kodi profile can read one user's folder: see [Kodi](../providers/kodi.md).
- **Subsonic** creates (and keeps replacing) a playlist on a
  Subsonic/Navidrome server the admin configures as a mirror target — a
  separate connection from the one used to *read* playlists if Subsonic is
  your active provider, even when it happens to point at the same server.
  Tracks are matched onto the target by artist/album/title, so this works
  best when the target server indexes the same music library Trobar does;
  a track it doesn't have is left out of that copy rather than erroring,
  and counted in the mirror's coverage (below).
- **Jellyfin** does the same against a Jellyfin server — its own
  independent mirror-target connection, again separate from an active
  Jellyfin provider connection even when both point at the same server.
  Matched the same way (artist/album/title); a track the target doesn't
  have is left out and counted, the same way.

    One thing here depends on the **server's version**, not on anything
    Trobar chooses. If a source playlist lists the same track twice,
    Jellyfin 10.11 collapses it to a single entry, while Jellyfin 12.0
    keeps both — it dropped the constraint that made a repeat impossible.
    Measured on 10.11.11 and 12.0.0. So the same source playlist can
    produce a mirror with a different track count on two different
    servers, and neither is a fault: 12.0 reproduces what your playlist
    actually says.
- **Emby** does the same against an Emby server, matched and
  connected the same way as the Jellyfin sink. One Emby-specific quirk:
  Emby reliably reverts the mirror's descriptive comment a few seconds
  after any write that adds tracks (an internal metadata refresh it
  schedules itself, outside Trobar's control) — the playlist name and its
  track list are unaffected, only that one comment field.
- **Whose account, on Jellyfin and Emby.** A playlist that belongs to a
  household member whom an admin has mapped to their own Jellyfin or Emby
  account (Administration > Configuration) is mirrored into **that
  member's account**, so each person finds their own playlists there,
  as Kodi profiles do, and only they see it (on Jellyfin, a member's copy is
  made private; Emby keeps a user's playlists to that user anyway). That needs the mirror target to be **the same
  server as the library connection**, because the mapping is made on the
  library server; Trobar compares the two servers' ids once per sync. On a
  different server, and for a member without a mapping or a playlist with
  no owner, the copy goes into the mirror target's own account, as before.
  If the account a copy belongs in changes (a member is mapped, unmapped or
  remapped, or the mirror account is changed), the copy is moved: the old
  one is deleted and a new one written in the right account. A copy is
  never written into an account other than the one it was made in.

- **Music Assistant** keeps a copy in Music Assistant, through its one
  connection (the same one it is read through), since its playlists are
  shared by all its users. The copy's name ends in `_Trobar_`. Tracks are
  found by file path, then by artist/album/title. Music Assistant keeps a
  track at most once, so a repeated track is mirrored once; and it doesn't
  report refused tracks, so every write is confirmed by reading the copy
  back. Details, and which account's token to use, on the
  [Music Assistant](../providers/music-assistant.md#mirroring-into-music-assistant)
  page.

- **Plex** keeps a copy on a Plex Media Server the admin configures as a
  mirror target (its own URL and token, separate from a Plex provider
  connection even when both are the same server). The copy belongs to the
  token's Plex account, and its name ends in `_Trobar_`. Tracks are found by
  their folders and file name, then by artist/album/title. Plex keeps a track
  at most once, so a repeated track is mirrored once; and it accepts tracks
  it doesn't have without saying so, so every write is confirmed by reading
  the copy back. See [Plex](../providers/plex.md#mirroring-into-plex).

Writing back to a streaming provider isn't implemented.

- The filesystem mirror is identified by a distinctive name suffix and an
 internal marker line, so Trobar never overwrites or deletes a `.m3u` file
  you placed in that folder yourself — only files carrying its own marker.
  The Subsonic, Jellyfin, Emby, Music Assistant and Plex mirrors have no
  equivalent file-clobbering risk to guard against: every write either
  creates a fresh remote playlist or replaces one by the remote id Trobar
  itself stored on a previous write.
- An admin sets the mirror folder, or a Subsonic/Jellyfin/Emby/Plex mirror-target's
  URL/credentials, once each in **Administration > Configuration**; after
  that, mirroring a playlist to any sink is available to any household
  member, not just the admin. Clearing a mirror target's fields and saving
  disconnects it — every playlist mirroring to it starts failing gracefully
  with a clear "not configured" message rather than continuing to write
  against stale credentials.
- Renaming a playlist in Trobar renames its Subsonic, Jellyfin, Emby or Plex
  mirror to match on the next sync (not its Music Assistant copy, which only
  an admin can rename: turn that mirror off and on to recreate it); the filesystem mirror instead gets a
  fresh file under the new name (the old one is removed) since the
  marker/filename scheme is how that sink tracks identity.
- **Administration > Playlist mirrors** has two collapsible sections.
  **Targets** lists only the targets that are set up, each with its state:
  ✓ ready or connected; a warning when it is reachable but a playlist's last
  write to it failed; an error when the server can't be reached or the
  folder can't be written. Each line links to that target's settings.
  Lidarr sits apart, under **Requests**, since it isn't a mirror. With no
  mirror target set up, the section says so and links to set one up.
  **Playlists** lists every mirrored playlist with its coverage, one line
  per sink, each naming the sink and, if its last write failed (folder not
  writable, a naming conflict with a non-Trobar file, the target server
  unreachable, or none of the playlist's tracks resolving on the target),
  the reason. Collapsed, each section's header keeps a summary and its
  warnings. With nothing set up at all, the tab explains what mirroring is
  instead.
- **Coverage per target.** A server mirror line (every target but the
  folder) says how many of the tracks Trobar sent are on the target, e.g.
  "40 / 64 on Jellyfin · 24 not on Jellyfin". **Show** lists the missing
  ones (up to 100) with a reason: not on the target (it has no matching
  track), or refused (the target accepted the write, then its copy didn't
  hold the track; only Music Assistant and Plex check this, by reading
  their copy back). It also gives the on-target count of the last 5 writes,
  so you can see whether the gap is closing. The playlist row's mirror icon
  says the same count when you hover it. The folder mirror has no target:
  its gaps are the tracks not matched locally, which the playlist's
  unresolved tracks already list.
- **Edits overwritten.** A mirror is a copy: Trobar's playlist is the
  source, and each write puts the copy back the way Trobar has it. When
  someone changed the copy since the last write (added a track there, or
  removed one), that line also says e.g. "3 edits overwritten", the folder
  included. **Show** lists them (up to 100), each as added there and
  removed, or removed there and put back. To keep a change, make it to the
  playlist in Trobar. The playlist's owner sees the same count on its
  mirror icon; other members who can see the playlist don't.

## Requesting missing albums from Lidarr

A playlist can have gaps: tracks that don't resolve to anything in your
library at all, not just tracks the current device's storage budget left
out. Where the gap is an entire missing **album**, and you run
[Lidarr](https://lidarr.audio/), "Request missing albums…" asks Lidarr to
start watching for it — one opt-in toggle per playlist, next to the Mirror…
button.

This is a request, not a mirror: nothing is copied anywhere, and nothing is
searched for immediately. Enabling it puts each missing album on Lidarr's
**wanted list, monitor-only** — Lidarr's own scheduled search is what
actually finds a release later, on its own timeline. The requests go out in
the background, one album at a time, so turning the toggle on answers
straight away and the playlist shows the outcome once they've been sent.
Turning the toggle back
off stops *future* gaps from being requested; it never un-monitors or
removes anything already asked for. Every household member who can see the
playlist can toggle it — same visibility rule as the Shared/Private pill
above and the mirror sinks.

A few things shape when this can help:

- **Same album, requested once, ever — not once per playlist.** If the same
  missing album shows up as a gap in two different playlists, it's still
  only asked from Lidarr the first time either one is enabled. A later sync
  of the other playlist recognizes it's already been requested and does
  nothing further.
- **The button is disabled, with a hint explaining why, whenever nothing
  could happen if you clicked it** — either Lidarr isn't connected yet (ask
  an admin), or this specific playlist's source gives no album information
  on its unresolved tracks at all. Roon and iTunes/Apple Music playlists
  always fall in the second group; the artist/title Trobar has for an
  unresolved Roon or iTunes track doesn't come with an album name to look up.
- **A request that partially fails is not retried.** Lidarr's own API needs
  two calls to fully request an album; if the first succeeds but the second
  doesn't, that album is left exactly as a full lookup failure would be —
  recorded once, not retried automatically. An admin who notices one stuck
  can always finish it by hand directly in Lidarr.
- **An album is asked for again if Lidarr didn't answer.** When Lidarr can't
  be reached, nothing is recorded for that album, so the next run (the next
  sync, or turning the toggle on again) tries it again. Only an answer from
  Lidarr, even a failing one, counts as asked.
- **Feedback is deliberately minimal**: a small "requested N albums, last
  run HH:MM" line, or an error if the last run hit one. A later run with
  nothing new to ask for keeps those numbers rather than showing 0. There's no live
  polling of Lidarr's own state — the gap count on the playlist itself
  dropping over time, as Lidarr finds and Trobar's next scan picks up new
  files, is the real signal that a request worked.

An admin connects Lidarr once, in **Administration > Configuration**: a URL
and API key, then — once that pair is confirmed live — a root folder,
quality profile, and metadata profile chosen from Lidarr's own lists (a
"Refresh options" button fetches them). All three profile fields are
required before any playlist's toggle becomes usable. Clearing the URL/API
key and saving disconnects Lidarr entirely and also clears the three profile
choices, since they're specific to that one Lidarr instance and would be
wrong pointed at a different one. **Administration > Playlist mirrors**
shows Lidarr's state under **Requests** (just a check when all is well), and
lists Lidarr-enabled playlists alongside the mirrored ones.
