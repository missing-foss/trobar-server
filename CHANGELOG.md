<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Changelog

What changed for someone running Trobar, by version, in the
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) shape. A change that
needs something from you when you upgrade links to its section in
[Upgrading](docs/operations/upgrading.md), which has the steps.

A release's date is its tag's. Every release tag needs a section here: the
release workflow refuses a tag without one.

The oldest entry here is 2.4.0, and not every version since has one. Earlier
history is in the git log.

## [Unreleased]

## [2.20.1]

### Fixed

- **With forward auth, every page and address now checks the proxy's headers**,
  the shared secret included, as the documentation says.
- **The emergency port no longer reads a proxy's headers**, as there is no proxy
  in front of it, and runs on the same web server as the normal port.
- **Covers and artist pictures are checked before they are shown.** Trobar now
  shows JPEG, PNG, WebP, GIF, BMP and AVIF pictures. For anything else it uses
  the picture in the album's folder, or none.

## [2.20.0]

### Added

- **Changing the library source asks what to do with the old connection.** The
  review step says what still uses it, such as a playlist mirror or members'
  own Plex accounts, and lets you keep it or remove it. Until now it was
  always kept, with nothing said. See
  [Changing the library source](docs/administration.md#changing-the-library-source).
- **Connect AcoustID with one button.** Under Administration → Playlists,
  **Connect AcoustID…** opens acoustid.org, where you approve Trobar, instead
  of registering an application and copying keys. Pasting a user key still
  works. **From 1 January 2027 AcoustID refuses lookups without a user key**:
  if yours has only an application key, connect before then. See
  [Upgrading](docs/operations/upgrading.md#acoustid-connect-and-trobars-own-application-key-2200).
- **Connect Plex or Jellyfin in the setup wizard.** The wizard has **Connect
  Plex…** and **Connect with Quick Connect…**, as Administration does, instead
  of asking for a token or an API key. Pasting one still works. See
  [First run](docs/getting-started/first-run.md).
- **The login page says why it keeps coming back over http.** Browsers keep
  the login cookie only over https, so logging in over plain http led back to
  the login page with no message. It now says so, with what to do. The new
  [Without https](docs/getting-started/installation.md#without-https) section
  covers a server reached only over http on a home network, and
  `SESSION_COOKIE_SECURE` can be set in `.env`: the reference
  `docker-compose.yaml` didn't pass it on. The default hasn't changed.
- **Check which of your playlists are shared.** Older versions shared
  playlists by default, and never told their owners. On a server with two
  accounts or more, a notice under the bell now tells each owner how many of
  theirs the other accounts can see. It opens a list, with whose devices each
  one is on, where you turn them private one by one or all at once. The same
  list opens from the Playlists page as long as you share one. Upgrading
  changes nobody's sharing. See
  [Playlists](docs/using/playlists.md#checking-what-you-share).
- **Say whose a playlist is.** Some playlists arrive without an owner, from a
  shared Music Assistant connection or a playlist file for example, so every
  account sees them. An admin can now give one to a member from its **No
  owner** pill: it is private to them until they share it, and later syncs
  keep that. See
  [Playlists](docs/using/playlists.md#giving-a-playlist-to-a-member).

- **Phones can send plays themselves.** With **Let my phones send plays
  themselves** on your Profile, off by default, a phone sends what it played
  straight to your ListenBrainz or Maloja, also when it can't reach the
  server. It gets a copy of your own keys for that, over https only, and your
  Profile lists the phones that hold one. Last.fm too, once an administrator
  allows it under Administration. It needs an Android app newer than 2.17.0,
  and `TROBAR_TRUSTED_PROXY` naming your proxy. See
  [Privacy](docs/privacy.md#what-it-keeps) and
  [Networking](docs/operations/networking.md#trusted-proxy-and-rate-limiting).

- **Folders the library scan couldn't open.** **Status → Health** names each
  one with the system's reason. Until now the page said nothing about the
  files inside. See
  [Troubleshooting](docs/troubleshooting.md#library-scanning).

- **Music you copied by hand is asked about before it goes.** When a file you
  copied to a device yourself was covered by a selection and no longer is,
  the server now tells the device's app, so that it can ask whether to keep
  or delete it. Until you answer, the file stays and still plays; an app that
  doesn't ask yet keeps it. See [Devices](docs/using/devices.md).

- **A download leaves a file that isn't Trobar's alone.** The server now tells
  a device's app whether Trobar itself put a file where a download would go,
  so that the app can leave one you copied there yourself.

### Changed

- **The setup wizard names every listening history service**, with what each
  needs: ListenBrainz, Last.fm, Maloja and Koito. It used to ask for a Last.fm
  key alone, which is optional and now says so.
- **Your own files and a device's format.** After a format change, Trobar
  writes its version beside a file you copied by hand in the old format, and
  offers yours for deletion. Before, your file stood in for the new format.
- **A busy database no longer notifies anyone.** The notice under the bell and
  on phones is gone. **Status → Health** has **Slow saves** instead: how many
  saves kept the database busy for 10 seconds or more, by what was saving. A
  change you make that can't be saved says so on the page, and a background
  task that couldn't save is tried again before it shows there. See
  [Troubleshooting](docs/troubleshooting.md#database-is-locked-http-503).
- **Sync to… ticks your device when there is only one.** With two or more, it
  still ticks the ones you last chose.

- **Auto-fit leaves room for music you copied by hand.** On a device with a
  storage limit, tracks you copied there yourself that are also in the
  library now count against the limit when auto-fit chooses albums. Before,
  it could fill the space they take, and the folder went over its limit. At
  its next refresh, auto-fit may pick fewer albums on such a device, and those
  that no longer fit are removed at the next sync. Your own files stay.

### Fixed

- When AcoustID refuses a key, the bell's notice says which one, the
  application key or the user key, and opens that field; it used to open the
  user key field every time. Under Administration → Playlists, the refused
  field and the section's header say so too, until AcoustID answers a lookup
  or that key is changed.
- Administration and the documentation said that sending plays to Last.fm needs
  a Last.fm Pro account. Only reading does, and creating a new key: Last.fm
  changed this on 26 November 2026.
- **A hidden notice shows again when its problem comes back.** One about a
  connection, a history service, a device's files to review or a missing
  break-glass password could stay hidden for good once hidden.
- **A notice goes as soon as the setting is corrected.** After a connection
  or a history service was fixed in Trobar, its notice could stay for up to
  five minutes.
- A program that opens connections and leaves them open no longer keeps
  everyone else out. The server stopped accepting anyone at 100 open
  connections and kept an unused one for an hour; it now accepts about 500 and
  closes an unused one after 5 minutes. When the limit is reached, the log says
  how many are idle and which addresses hold them. See
  [Troubleshooting](docs/troubleshooting.md#the-server-answers-nobody-for-a-few-minutes-then-recovers).
- **A playlist sync no longer blocks other saves.** Matching a large playlist
  to a large library could keep the database busy for many seconds. It is now
  done before anything is written.
- A phone gets the notices about its owner's history services too: a
  ListenBrainz, Last.fm, Maloja or Koito that refuses or doesn't answer. Only
  the web page had them, and each time a phone asked, the server logged
  "the history checks failed".
- **Refreshing the web page keeps you on it.** The page showed Home until
  everything had loaded. An open playlist now has its own address too, so a
  refresh or a bookmark reopens it, and the browser's Back button closes it.
  Status and About show their content when opened that way, and a list says
  it is loading rather than that it is empty.

- **Searching the Library for an album.** Opening the artist it finds now
  brings the album into view and marks it. The counts above the list no
  longer change during a search: they are the whole library's.

- **A playlist's page.** A playlist made on a player names the player, and
  says it is already there. A track with no artist in the playlist file
  shows the one its folder names, or says the artist is unknown.

- **Lidarr.** The playlist list says in words why an album couldn't be
  requested, instead of a code.

- **Devices: figures that agree.** A device's card says what Trobar put on it
  and, apart, what is still to be sent; before, both were counted as used, and
  a track to be converted at its full size. Tracks you copied by hand that
  are also in the library now count as music already in the folder. A device
  that is off no longer says "Syncing…" for the tracks waiting for it. A
  single file the library doesn't have is named. Free space is "on the
  device", not "on the card".

## [2.19.0]

### Added

- **A warning for long holds on the database.** A save that keeps the
  database to itself for 2 seconds or more is logged with what held it and
  for how long; at 10 seconds administrators also get a notice under the
  bell, once a day for each holder. "Database is locked" is logged with
  whoever held the lock. See
  [Troubleshooting](docs/troubleshooting.md#database-is-locked-http-503).

- **Members confirm their own Jellyfin account.** With a Jellyfin library
  source read with an API key, a member can confirm on Profile which
  Jellyfin user is theirs, by approving a Quick Connect code, instead of an
  administrator matching it. Trobar keeps no key of theirs. See
  [Jellyfin](docs/providers/jellyfin.md#members-own-playlists).

- **Jellyfin Quick Connect.** The Jellyfin library source no longer needs an
  API key: **Connect with Quick Connect…** shows a code you approve in any
  Jellyfin app, and Trobar reads as that user. Members' own playlists still
  need an API key, which can still be pasted. **Change library source…** offers
  it too. See [Jellyfin](docs/providers/jellyfin.md#quick-connect).

- **Connect Plex.** The Plex library source no longer needs a pasted token:
  **Connect Plex…** opens plex.tv, where you allow Trobar, and Trobar keeps
  only the key to your one Plex server. When Plex stops accepting it, the card
  says the connection has ended. Pasting a token still works. **Change library
  source…** offers it too. See [Plex](docs/providers/plex.md#connecting).

- **Connect Plex for the mirror target.** The Plex mirror target has its own
  **Connect Plex…**, under Playlist mirroring, the same as the library
  source's: it keeps the key to the one server the copies go to, and pasting
  a token still works. Its connection and the source's are separate. See
  [Mirroring into Plex](docs/providers/plex.md#mirroring-into-plex).

- **Monkey's Audio** (`.ape`) files are scanned into the library, with their
  tags, MusicBrainz ids and cover. They're lossless, so a device set to MP3
  gets them transcoded like FLAC. As for WavPack, their tags are read with
  `ffprobe`, which comes with ffmpeg. See
  [Supported formats](docs/using/library-selections.md#supported-formats).

- **Musepack** (`.mpc`, `.mp+`) files are scanned into the library, with their
  tags, MusicBrainz ids and cover. Few players read them, so a device set to
  MP3 gets them transcoded like Opus, at no more than their own bitrate.

- **Profile → Accounts** shows only the accounts you have set up. Each of
  *Streaming accounts* and *Scrobbler accounts* says what it is for, shows
  one card per account, and offers **Add…** with the services left, saying
  what each gives and needs. Tidal and Spotify are added by signing in
  there, and are offered only once an administrator has turned them on.
- Koito feeds Suggestions (top-played and recently played), the Most played
  chart and a device's auto-fit, as Maloja does; before, it fed history-rule
  playlists only. With its login gate on, each read sends your Koito API key.
- Device plays by metadata: a device can report a play of music another app
  played by its artist and title (App API level 8). One that matches a
  library track counts like any other play; one that doesn't is forwarded
  to the services its owner chose, and stays out of Most played and
  suggestions.
- Where plays go, from the phone: the App API reads whether an account keeps
  its plays and which scrobbling services they're sent to (level 10), and
  switches both (level 11), by the same rules as the web Profile. Connecting
  a service still happens on the web Profile.
- Player profiles: a device can have its playlists written in its player's own
  format. The first is for Hidizs players: one `.m3u` per playlist in the
  card's `playlist_data` folder, one track per line from the card's drive
  letter. A client reports the folders it finds at the top of the card, so
  the web page can suggest the profile; it's never applied by itself. A
  client gets a profile's format only if it says it writes it; any other
  client keeps getting the standard `.m3u8` files.
- Devices tab: a device's **Playlists** setting in its editor (standard or
  Hidizs), a *Hidizs playlists* badge beside its name once chosen, and, when
  the card has a Hidizs player's folder, a suggestion to write playlists for
  the Hidizs or keep the standard format. The desktop app's part follows.

- On a device set to an MP3 format, **Opus** files are now sent as MP3, at no
  more than their own bitrate, instead of as `.opus` files many players can't
  read. Opus tracks a device already has stay as they are. See
  [Supported formats](docs/using/library-selections.md#supported-formats).
- A track sent again under a new name, after a device's format changes, names
  the file it replaces in `GET /api/device/changes` (`replaces`), so the app
  can offer the old file for deletion.
- **WavPack** (`.wv`) files are scanned into the library, with their tags,
  MusicBrainz ids and fingerprint. They're lossless, so a device set to MP3
  gets them transcoded like FLAC; a *hybrid* WavPack file counts as lossy and
  is copied as it is. Their tags are read with `ffprobe`, which comes with
  ffmpeg. See [Supported formats](docs/using/library-selections.md#supported-formats).

- A device's manifest can carry the **tags** of its files. A file whose path
  matches nothing in the library is then matched by artist, album, title and
  duration, so a library copied onto a player by hand, under its own folder
  layout, isn't downloaded a second time. Such a file is never deleted by a
  sync: with **Keep device content** off, a track no selection needs any more
  is forgotten instead, and the file stays. See
  [Architecture](docs/reference/architecture.md#database-loss-recovery).
- **`POST /api/device/held`**: before it downloads, a device can send the
  files it holds that Trobar didn't put there, with their tags. One that is a
  track it is about to download counts as that track, at its own path, so
  music added to a player by hand after pairing isn't downloaded a second
  time. It matches nothing the device doesn't want, and a file it matches,
  being the person's own, is never deleted by a sync.
- **A page per playlist**, opened from its name in the Playlists list: its
  source and owner, its actions, its tracks in order (those not in the
  library greyed), and where it syncs, each device with **on the device** or
  the tracks still to go, **Remove from this device** and **Add to a
  device…**. See [Playlists](docs/using/playlists.md#a-playlists-page).
- The **Sync** tab opens on **By device**: a section per device you own or
  pinned, opening like Administration's, with when it last synced, its space,
  and what it gets by kind, each item with its size and whether it is on the
  device or how many tracks are still to go. **Remove from this device** says
  how many tracks it deletes and their size. The matrix is **By item**. See
  [Library and selections](docs/using/library-selections.md#the-sync-tab).

- **Status**, in the menu for everyone. An admin finds Library health, Source
  health and Background tasks there (they left Administration), loaded when
  opened and kept current while the page is visible, with the time of the
  last check; the header's source alert now says **see Status**. A member
  sees their own devices' last syncs and the state of their own linked
  accounts, with a way to fix one in Profile. See
  [Administration](docs/administration.md#status).
- **Similar artists from ListenBrainz**, by the artist's MusicBrainz id, with
  Last.fm as the fallback. Off by default: an admin turns it on under
  Administration › Listening › Similar artists. A second switch, under it,
  lets Trobar ask musicbrainz.org for the id of an artist whose tags carry
  none, once per artist, at most one request a second. An artist page with
  no similar artists says why. See [Privacy](docs/privacy.md) for what each
  sends.

- The Basket follows what you sent until it is on the device: each device's
  section has **Waiting to send** and **Sent**, with the tracks still to go.
  What **Add & send now** sent used to leave the Basket at once, with
  nothing to say where it went.

- Each track's **artist and album artist MusicBrainz ids** are read from its
  tags (`MUSICBRAINZ_ARTISTID`, `MUSICBRAINZ_ALBUMARTISTID`), for similar
  artists from ListenBrainz. A one-time background job re-reads the tags of
  files scanned before. See
  [Upgrading](docs/operations/upgrading.md#artists-musicbrainz-ids-a-one-time-tag-re-read-2190).
- A Koito with its login gate on can be read: add your **Koito API key**
  beside the Koito URL on your Profile (create it in Koito under Settings →
  API Keys). It is stored encrypted and sent with each read; the Profile
  says when Koito refuses it. Trobar never takes a Koito password.
- An **AcoustID user key** in Administration → Playlists, beside the
  application key (which is now labelled **AcoustID application key**). From
  1 January 2027 AcoustID refuses lookups that carry no user key: copy yours
  from your API key page at acoustid.org. The Playlists section warns while
  the application key is set without one.
- Rule playlists can fill from your listening history instead of your
  library's tags. In **New rule playlist…**, set **Fill from** to **My
  listening history**, then pick:
    - **Most played**: the tracks you played most in the last 30 days,
      90 days, 6 months or year;
    - **Forgotten favourites**: tracks you played before that period and not
      once during it, most played first.

  It reads the playlist owner's accounts from their Profile, whoever edits
  the rule: Last.fm and ListenBrainz usernames, Maloja and Koito URLs.
  Forgotten favourites reads Maloja and Koito for any span of time, and
  ListenBrainz and Last.fm as their entries under Changed describe. Last.fm uses the owner's own API key, else the
  admin's default. With several accounts, a track counts once, with its
  higher count, and tracks not in the library are left out. With no account,
  the dialog points to the Profile, and the playlist can't be saved until
  there is one. The playlist fills when saved, then at most once a day with
  the playlist sync. A service that doesn't answer leaves it as it was,
  never empty. Nothing is written to any history service.
  See [Listening history](docs/using/suggestions.md#reading-and-sending-listening-history).
- Koito as a listening history source: each person can give their Koito's
  URL on their Profile, under Scrobbler accounts. It is read without a key,
  for history rules only. A Koito with its login gate on can't be read, and
  the Profile says so. The URL follows the same address rules as the Maloja
  URL.
- Each published release now also publishes the server's Docker image,
  `ghcr.io/missing-foss/trobar-server`, for linux/amd64 and linux/arm64,
  tagged `X.Y.Z`, `X.Y` and `latest` (a pre-release gets its `X.Y.Z` tag
  only). It is signed with cosign, keyless, and carries a build provenance
  attestation. To verify a release's image:
  `gh attestation verify oci://ghcr.io/missing-foss/trobar-server:X.Y.Z --repo missing-foss/trobar-server`,
  or `cosign verify ghcr.io/missing-foss/trobar-server:X.Y.Z --certificate-oidc-issuer https://token.actions.githubusercontent.com --certificate-identity-regexp '^https://github.com/missing-foss/trobar-server/\.github/workflows/release\.yml@refs/tags/v'`.
  Building the image from source works as before.
  See [Releases](docs/project/releases.md).
- A page for households with iPhones: there is no Trobar app for iOS, and
  what works instead, with Trobar mirroring its playlists to a server that
  free iPhone apps read. See [iPhones](docs/clients/iphone.md).
- Each release carries an **SBOM**, `trobar-server-X.Y.Z.cdx.json`
  (CycloneDX JSON), and a `SHA256SUMS` listing it. The SBOM lists the
  Python packages the server runs, with their versions and hashes, the
  web libraries, fonts and icons shipped in its pages, and the Docker
  image's base, by digest. See [Releases](docs/project/releases.md).

### Changed

- A device's card says in words how much music is already in its folder
  besides Trobar's files, under the usage line, whether or not the device
  has a size limit. Before, it was only a grey slice of the limit's bar,
  with no text, and with no limit there was no bar at all.
- Profile's Accounts tab is grouped into four sections that open and close
  like Administration's: Sign-in, Streaming accounts, Scrobbler accounts and
  Plays from my devices. A closed section's header still shows a summary and
  any warning. Which sections are open is remembered for each person on the
  server, so it follows them to another browser; until they first open or
  close one, the sections with a warning are open.
- A track tagged as disc 1 of a single-disc album is no longer named
  `CD1-NN` on a device. Trobar now reads the album's disc total from the
  tags (`DISCTOTAL`, or `1/2`), and disc 1 keeps `CD1-` only when there are
  several discs; later discs keep their `CD2-`, `CD3-` prefix. A one-time
  background job reads the total for files scanned before; until it reaches
  a track, that track keeps its name. Files a device already holds keep
  theirs. See [Upgrading](docs/operations/upgrading.md#disc-1-of-a-single-disc-album-loses-its-cd1--prefix-a-one-time-tag-re-read-2190).
- A file whose fingerprint failed because of its content (too short, no audio
  stream, data that can't be decoded) is no longer decoded again at every
  fingerprint pass: it waits until the file changes, or until an admin's
  **Full rescan**, which gives every such file one more try; the Health panel
  keeps listing it. Any other failure (a file missing or unreadable at that
  moment, a mount or network error, a timeout) is still tried again on the
  next pass. A file that had already failed before this version is tried once
  more, then classified.

- A file that can't be fingerprinted is logged on one line with fpcalc's
  own reason (*Empty fingerprint* for a track too short, *Could not open
  the input file*, *Error reading from the audio source*), instead of a
  traceback ending in *fpcalc exited with status 2*.
- A device's **Replaces…** button now reads **Replaces a device…**
  (**Remplace un appareil…** in French), so it no longer looks cut off.
- A file a device held when it was paired, recognised by its folder and
  file name, is now the person's own, as one recognised by its tags already
  was: switching *Keep device content* off no longer deletes it, and it is
  never listed as no longer on the server. A track Trobar delivered itself
  stays Trobar's. Devices paired before this version aren't covered.
- **Library** has one header line: the title and the library's counts
  (artists, albums, tracks) on the left, **Rescan** and **Full rescan** on
  the right with a scan's progress, result or error under them. The artist
  column keeps its search field, now full width, with the sort under it.

- Forgotten favourites works with ListenBrainz, alone or beside the other
  sources. "Not once during the period" reads every ListenBrainz listen of
  the period; "played before" is your all-time top 1,000 as ListenBrainz last
  computed it. With ListenBrainz alone the choice used to be greyed out.
- Forgotten favourites works with Last.fm too. "Played before" is Last.fm's
  own chart of the tracks you played before the period, which Last.fm caps
  at your 1,000 most played; "not once during the period" reads every
  scrobble of the period, so a track played even once in it is never called
  forgotten. Past about 200,000 scrobbles in the period, the dialog says so
  and a saved playlist keeps its tracks.
- Auto-fit ranks a device's albums by every listening history source its
  owner has: Last.fm, ListenBrainz, Maloja, and plays kept from their
  devices. It used to read Last.fm only. An album counts once, at its highest
  count in any of them. When one of them doesn't answer, a refresh keeps
  what the device has.
- When Last.fm refuses an API key, Trobar says whose key it was instead of
  "didn't answer". Since 1 December 2026, Last.fm answers a key only when
  its owner has a Last.fm Pro subscription. The message names your own key
  or this server's, and appears on the Last.fm dot, in Suggestions and Most
  played, under an artist's similar artists, on a device's auto-fit, in the
  rule-playlist dialog, and on your Profile when you connect Last.fm or send
  plays to it. If your own key is refused and this server's still works,
  Trobar uses this server's key, and your Profile says so. See
  [Suggestions](docs/using/suggestions.md#lastfm-keys-need-lastfm-pro).
- A track whose file leaves the music folder is no longer deleted from the
  devices that hold it. The server tells them it is no longer on the server,
  and the device keeps its copy until someone keeps it there for good or
  deletes it. A device's app that doesn't know this yet simply keeps the
  file. Unselecting a track still removes it, and Sync now no longer asks a
  device to download a track whose file has left. A device holding such
  tracks says so on the Devices page, and lists them when clicked.

- The Playlists tab's Sort has a direction: an arrow beside it shows ascending
  or descending, and a click reverses it. Each sort starts in its natural
  direction (name A to Z, the others most first), playlists that tie stay in
  name order, and the browser remembers the direction with the sort. The Name
  option no longer says "(A–Z)".

- Each person's Spotify refresh token is encrypted at rest, as Tidal's are since
  2.18.0, with the same key. The ones already stored are encrypted at the first
  start, and everyone stays linked. If the key is lost, each person connects
  Spotify again on their Profile.
  See [Upgrading](docs/operations/upgrading.md#spotify-refresh-tokens-are-encrypted-at-rest-2190).

### Fixed

- A device's storage usage, asked while another session deletes that
  device, answers "Device not found" instead of a server error.
- A device acknowledging a track with a malformed body (no track id, a
  status other than downloaded or removed, a size that is not a number of
  bytes) gets a 400 with a message instead of a server error.
- Sending a basket on a large library answers at once. The server looked
  through every track once for each artist or album on the device, and again
  for each item sent, holding the database for 20 seconds or more on a
  40,000-track library; background jobs that needed it in that time failed
  with "database is locked". An index on the album artist makes those
  lookups direct, and a send now updates each device once.
- A device's card says when it last synced even when that sync had nothing
  to download. It used to keep the time of the last sync that changed a
  track.
- On a device's card, the suggestion to write playlists for a Hidizs player
  sits on its own row, under the card's name and buttons and as wide as the
  card, instead of squeezed in beside the buttons.
- French puts a non-breaking space before every colon, so a narrow screen
  never wraps a colon onto a line of its own (*format : celles*), and two
  labels that had no space now have one (*Limite (Go) :*).
- Switching a device's format (Originals to MP3, say) gives it the new files
  again. Since the held-files report, the desktop app's report of the old
  files made the server take each one for the track it replaces, and keep it
  as the person's own: the device never got the new files, and the old ones
  were never offered for deletion. A file Trobar delivered to the device
  itself is no longer taken for a track. This doesn't repair a device that
  already went through a switch since then.

- A Subsonic mirror's description, "N of M present", counts the songs the
  copy really holds. Navidrome drops songs it doesn't know and says how many
  it kept; the description counted the songs sent instead.

- A Last.fm API key whose owner has no Last.fm Pro is now said to be
  refused, as Trobar already does for an invalid or suspended key: the
  Profile and the pages that read Last.fm name whose key it is, and a
  person's own key falls back to the server's. Since 1 December Last.fm
  answers such a key with an error Trobar didn't know yet, so the key was
  never said to be refused and nothing fell back.

- When AcoustID refuses the keys (a missing user key from 1 January 2027, or
  a wrong application or user key), tracks are no longer recorded as looked
  up with no match. The fingerprint job stops, fails with the reason in the
  job list, and the tracks are looked up after the next scan once the key is
  fixed.
- With ListenBrainz, Most played, Suggestions, history-rule playlists and
  auto-fit count exactly the period they name: the last 7 days, month,
  3 months, 6 months or year, read from your listens. They used to show
  ListenBrainz's calendar periods instead, so "last 6 months" could be January
  to June, and "last year" the previous calendar year.
- Suggestions, the most-played chart and auto-fit read a Last.fm account
  with a single top album, or a single recent track, in the period they ask
  about. Last.fm sends a lone result as an object rather than a list of one,
  and reading it used to fail.
- A compilation shows once, under its album artist (usually Various Artists),
  in Suggestions, in the Recently added and Recently released widgets, and in
  the most-played and recently played albums of a device play history. These
  used to list it once per performer; the Library has grouped by album
  artist since 2.17.0. Adding it from there selects the whole album, and once every device
  has it, it is no longer suggested. An album with no album artist is listed
  under its track artist, as before.
- A track a sync left out, for lack of room for example, stays to be
  downloaded. The server could take it as delivered once the desktop or
  Android app had sent back its fingerprints, and the next sync then asked about
  it as a missing file. This doesn't repair a track already recorded that
  way: when the app asks about it, choose to download it again.

## [2.18.0]

### Added

- Devices: album covers at the size a device asks for. `/api/device/changes?cover_size=N` lists up to 60 albums with a signed address each, and `GET /api/device/cover/<id>` answers those addresses, with no token, for a device that can't send one with an image request, such as a Garmin watch.
- Navidrome: each member can give their Navidrome username on Profile, proved once with their Navidrome password, which is never stored. Their Navidrome playlists then sync as theirs, private ones staying private, and their mirror copies go into their own Navidrome account. The account Trobar uses must be a Navidrome admin, and Administration says whether it is. A private Navidrome playlist whose owner isn't a member yet is visible to administrators only. See [Subsonic](docs/providers/subsonic.md#members-own-playlists-navidrome).
- Mirrors: when a write undoes edits made on a mirror's copy since the last one (a track added there, or one removed), Administration > Playlist mirrors says how many, the `.m3u` folder included, and **Show** lists them. The playlist's owner sees the count on its mirror icon. See [Playlists](docs/using/playlists.md).
- Integrations: `GET /api/integrations/playlists` says which playlists each device has and how complete each is, with the server's totals; `POST /api/integrations/actions/playlist-sync` starts a playlist sync, as the web UI's button does. Private playlists are listed without their titles. For Home Assistant playlist entities and a sync button. See the [integration API](docs/reference/integration-api.md#device-playlists).
- Source health: a playlist source that fails 3 syncs in a row, for at least 12 hours, shows in the header for admins until it recovers, and Administration lists every source and how it has fared. Integrations read it from `GET /api/integrations/playlist-sources`.
- Music Assistant: an admin can give each streaming account Music Assistant holds (a member's Tidal favourites, say) to that member, in Administration. Its playlists become theirs and private to them, and other members' device selections of them are removed at the next sync, after a warning that says how many.
- A device can set its own Artist images (Off, Small or Full) from the app, as the web UI can.
- A Sort choice on the Playlists tab: Availability, Most tracks, Newest in Trobar or Name. Each browser remembers its own.
- Public Tidal playlists by link, in the same box as Spotify and YouTube Music links: no Tidal account, read with the server's Tidal app, in full, with each track's ISRC for exact matching. See [Tidal links](docs/providers/tidal-links.md).

### Fixed

- Navidrome: when the account Trobar reads through is a Navidrome admin, other users' private Navidrome playlists were synced as household playlists every member could see. A private one whose owner isn't a member is now visible to administrators only, and members' selections of it are removed at the next sync.
- The Re-pair confirmation no longer says the current pairing stops working at once.
  It keeps working until the new app uses the code, within its 20 minutes.
- Signing in with SSO right after logging out no longer fails on the first try
  when another Trobar tab is busy: the sign-in keeps its state in a cookie of
  its own, which no other page can overwrite.
- A playlist mirrored to Emby keeps its note ("Trobar mirror — N of M present").
  Emby reset it a few seconds after each write; the note is now written again
  once after each sync or edit, 6 s after its last write.
- The login page's "or" divider and the setup steps' dots and connectors show
  in every theme, and the sign-in and setup buttons show their hover. They were
  invisible.
- The unmatched-tracks panel on a playlist, a device's unknown-files panel and
  the Shared badge follow the theme. In dark themes they were cream boxes with
  near-invisible text.
- Matching a playlist track whose title holds thousands of brackets or spaces
  no longer takes seconds: a title of 50,000 took about 15 s and now takes
  milliseconds.
- A playlist mirrored to Music Assistant and rewritten twice within a second no
  longer reports "the tracks are there, in a different order" when they are
  right.

### Changed

- Each person's Tidal refresh token is encrypted at rest, with the same key as
  the credentials that send plays. The ones already stored are encrypted at the
  first start, and everyone stays linked. If the key is lost, each person
  connects Tidal again on their Profile.
  See [Upgrading](docs/operations/upgrading.md#tidal-refresh-tokens-are-encrypted-at-rest-2180).
- App API level 7: on the phone, the Home album widgets (Suggestions, Recently added, Recently released) leave out albums already selected for that phone, and still fill to their size.

## [2.17.0]

### Security

- The pinned Python dependencies are up to date. This clears the published
  advisories that 2.16.0's pins carry in Authlib, Brotli, certifi, joserfc,
  Pillow, urllib3 and Werkzeug.
- Forward auth refuses a request without the identity header, and warns at
  start-up when it runs on the development server's fallback.
- Pairing a provider is admin-only.
- Changing a password asks for the current one. Logout, a password change or a
  reset end a session; sessions otherwise slide over a set lifetime.
- Last.fm uses HTTPS by default, and its API key stays out of the log.
- Rate-limit entries are dropped once their window has passed.
- OIDC login now requires the identity provider to return the nonce. A provider that doesn't will refuse logins. Standard providers, Authentik included, are not affected.
  See [Upgrading](docs/operations/upgrading.md#oidc-login-requires-the-nonce-2170).

### Added

- Rule playlists: a playlist filled from a rule over your library, refreshed on
  every playlist sync.
- Playlists made in Trobar: create, fill from the Library, reorder, rename and
  delete, and add a single track from an album's track list.
- Upload a `.m3u` or `.m3u8` as a playlist, and download any playlist as `.m3u8`.
- Share a Tidal playlist with another member, one-way or two-way, once an admin
  allows it. Its invitations show as a badge in the header.
- Choose which selected playlist a watch plays.
- Playlist sync on a schedule, and after a library scan that changed tracks.
- Each playlist mirror shows what it holds, run by run.
- Administration can run the setup wizard again.
- Cancel a running job. Jobs stop cleanly when the server shuts down.
- `/healthz`, a cheap health check.
- A backup recipe for a running server.
- AIFF files are scanned.
- Album covers: a picture beside the files counts when none is embedded, and
  thumbnails have a small cached variant.
- Finished transcodes are kept in a capped disk cache.
- Sync to… shows, per device, what it holds, this send, and its room.
- App API level 3: make playlists from the phone.
- Devices can report plays, kept only for someone who turned that on. While
  it's on, they feed that person's Suggestions and Most played. While it's off,
  they stay stored but aren't used. The switch is under Profile, with a way to
  delete what is stored.
- Plays you keep can go on to your own Maloja, ListenBrainz or Last.fm, each its own
  switch: new plays only, once each. Their credentials are stored encrypted.
- App API level 4: see what is selected for a device from the phone, and remove it.
- The App API serves a Playlists widget for the app's Home: what has most left to sync to a device.
- Clicking an album opens it: a larger cover, the year and the track list, with the album or one track to add to the basket or a playlist. A checkbox on the cover now selects several albums, and the list view's Tracks button is gone.
- App API level 5: an album's tracks.
- App API level 6: the library by album artist, with what an artist appears on.
- A playlist added by a public link carries a link badge in the playlist list, and each link in the "Add a public playlist by link" panel shows its provider's icon.

### Changed

- Pairing codes last 20 minutes, not an hour.
  See [Upgrading](docs/operations/upgrading.md#pairing-codes-last-20-minutes-2170).
- Playlists match by MusicBrainz recording id, after a one-time tag re-read.
  See [Upgrading](docs/operations/upgrading.md#playlists-match-by-musicbrainz-recording-id-a-one-time-tag-re-read-2170).
- The first library scan reads every file once.
  See [Upgrading](docs/operations/upgrading.md#the-first-library-scan-reads-every-file-once-2170).
- ALAC in `.m4a` is now transcoded.
  See [Upgrading](docs/operations/upgrading.md#alac-in-m4a-is-now-transcoded-2170).
- New downloads go into album-artist folders.
  See [Upgrading](docs/operations/upgrading.md#new-downloads-go-into-album-artist-folders-2170).
- An album selection includes the album's guest tracks.
  See [Upgrading](docs/operations/upgrading.md#an-album-selection-includes-the-albums-guest-tracks-2170).
- The Library groups albums by album artist, and an artist selection
  includes theirs.
  See [Upgrading](docs/operations/upgrading.md#the-library-groups-albums-by-album-artist-an-artist-selection-includes-theirs-2170).
- Playlists have one Actions menu per row. Devices has a tab of its own.
- Five actions that throw something away now ask first, and switching off Keep
  device content says how many tracks will go.
- Matching uses the album to break ties, takes ISRCs from Tidal and Spotify,
  and compares normalised titles.
- Device-made playlists: a match by file name is a suggestion to accept.
- The selections table locks boxes, confirms an untick and offers Forget.
- Suggestions and Most played say when a history source didn't answer, and those
  services' answers are kept for five minutes.
- The image holds no unit tests or build-only inputs.
- Accessibility: named form controls, one dialog behaviour, a visible focus ring,
  a skip link, and larger touch targets.

### Fixed

- A library scan no longer holds up logins and syncs while it reads files, and
  writing a playlist's mirrors no longer holds them up while it reaches the
  target.
- A library scan refuses to remove most of the library, and keeps what it
  couldn't read. A moved file keeps its track, and a file vanishing mid-scan no
  longer stops the scan.
- A rescan reaches the devices, and a playlist's changes reach the devices that
  select it.
- A failed transcode no longer sends an empty success.
- An unreachable identity provider no longer fails sign-in or logout.
- Setup wizard: a rejected setting stops the step.
- Web UI: failed calls report an error instead of passing silently.
- Basket: an older answer can no longer bring sent items back.
- Log out works: the menu sent a request the server refuses. It's hidden where
  a proxy owns the session.
- An artist's count of albums they appear on now matches the list when two albums share a name.
- Scheduled and after-scan playlist syncs now run on an install older than the setup wizard, which never recorded setup as done. Such an install can't go back to an older build without restoring its backup.
  See [Upgrading](docs/operations/upgrading.md#going-back-to-2160-needs-the-backup-2170).
- The Playlists tab no longer sits empty for seconds after a page load on a large library: the selection list reads its album counts in one query, and the playlists no longer wait for it.
- A playlist from a linked Tidal or Spotify account no longer also appears as Music Assistant's copy of it.
- Switching away from Roon stops the connection to it at once, with no restart, and saving settings no longer reconnects it.
- Tidal playlists are listed from the address Tidal now serves them at. Tidal retired the old one, which made each Tidal sync fail at that first step.

## [2.16.0]

### Added

- Mirror targets: Plex, Music Assistant, and Jellyfin and Emby mirrors that write
  each member's copy into their own account.
- Playlists made on a device are read back into Trobar and sent to the mirrors.
- Public Spotify playlists by link, an unofficial source capped at 100 tracks.
- Music Assistant as a library provider and an extra playlist source.
- Maloja as a listening-history source.
- Lidarr: request a playlist gap's missing album.
- App API level 2, with the playlist section.
- Home: each paired device keeps its own widget set, and devices can have an icon.
- The Occitan rosette and five themes.

### Changed

- Filesystem mirrors move into per-user folders.
  See [Upgrading](docs/operations/upgrading.md#filesystem-mirrors-move-into-per-user-folders-2160).
- Pairing shows a short code for every device.
  See [Upgrading](docs/operations/upgrading.md#pairing-shows-a-short-code-for-every-device-2160).
- Administration: named, collapsible sections, Users and Delegations in one tab,
  a Playlist mirrors tab, and a guided switch of library provider.

### Fixed

- Library search finds album titles, and tags with typographic hyphens or accents.
- In dark mode, the sync toast's text is readable.
- Roon: the Artists menu is found reliably.
- The web page no longer runs its startup twice per load.

## [2.15.0]

### Security

- Fixed an open redirect in the referrer guard, and contained stored-path joins.

### Added

- The App API: a prefix authenticated by a device's token, acting as its owner,
  with library, basket, selection, device and dashboard routes.
- Public YouTube Music playlists by link, no account.
- Read one folder outside the music root as a playlist source.
- The integration API exposes what else is in a device's music folder.

### Changed

- What is already in a sync folder counts against a device's size limit.
- A reinstalled app can re-pair with the device it already had.
- The Emby provider warns that it stops authenticating against Jellyfin 12.0.

### Fixed

- `.m3u` entries with accents, written in a Windows codepage or another Unicode
  form, resolve.
- Deleting a device no longer leaves its basket items without device links.
- Deleted devices are dropped from the picker's remembered destinations.

## [2.14.0]

### Added

- The artist album-count quiz, "duel the bard".

### Changed

- Dependency updates, including cryptography and tinytag.

## [2.13.0]

### Changed

- The four mirror buttons collapsed into one picker.
  See [Upgrading](docs/operations/upgrading.md#the-four-mirror-buttons-collapsed-into-one-picker-2130).

## [2.12.0]

### Added

- Mirror health is visible to integrations.
  See [Upgrading](docs/operations/upgrading.md#new-mirror-health-is-visible-to-integrations-2120).

### Changed

- The device picker replaced the per-row buttons.
  See [Upgrading](docs/operations/upgrading.md#the-device-picker-replaced-the-per-row-buttons-2120).
- Anything staged in your basket is cleared by this upgrade.
  See [Upgrading](docs/operations/upgrading.md#anything-staged-in-your-basket-is-cleared-by-this-upgrade-2120).

## [2.11.0]

### Added

- Request missing albums from Lidarr.
  See [Upgrading](docs/operations/upgrading.md#new-request-missing-albums-from-lidarr-2110).

## [2.10.0]

### Added

- Mirror playlists to Subsonic/Navidrome, Jellyfin, or Emby.
  See [Upgrading](docs/operations/upgrading.md#new-mirror-playlists-to-subsonicnavidrome-jellyfin-or-emby-2100).

### Changed

- Newly-synced playlists from a personal account start private, not shared.
  See [Upgrading](docs/operations/upgrading.md#newly-synced-playlists-from-a-personal-account-now-start-private-not-shared-2100).

### Security

- An integration token's owner is re-checked on every use, not just at
  minting.
  See [Upgrading](docs/operations/upgrading.md#an-integration-tokens-owner-is-re-checked-on-every-use-not-just-at-minting-2100).

## [2.9.0]

### Security

- Integration tokens minted by non-admins are revoked.
  See [Upgrading](docs/operations/upgrading.md#integration-tokens-minted-by-non-admins-are-revoked-290).

## [2.4.0]

### Changed

- Fingerprints need a library scan before device recovery can match against
  them.
  See [Upgrading](docs/operations/upgrading.md#fingerprints-need-a-scan-24x).
