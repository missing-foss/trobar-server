<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# First Run & Setup Wizard

In `AUTH_MODE=local`, the first visit as the admin opens a short setup
wizard. The very first login attempt creates the admin account — which is why
you set `ADMIN_USERNAME` **before first launch**, so a stranger who reaches a
fresh instance first can't claim it (see [Authentication Modes](authentication.md)).
If the login page keeps coming back over plain http, see
[Without https](installation.md#without-https).

Under `oidc` and `forward` there is no wizard: the admin is whoever signs in as
`ADMIN_USERNAME`, and the provider and listening-history settings are made in
[Administration → Configuration](../administration.md#configuration). The
music folder is the `MUSIC_ROOT` environment variable (see
[Environment variables](../reference/environment.md)).

## The wizard steps

### 1. Confirm the music root

The wizard verifies the folder is readable and warns if it is mounted
writable (it should not be — Trobar treats your library as read-only truth).

### 2. Pick a provider

A provider is where playlists and library niceties come from. One provider is
active at a time.

| Provider | What you get | What it needs |
|---|---|---|
| Filesystem | Library browsing + sync only, zero dependencies | Nothing — just the music folder |
| Roon | Playlists, live pairing status | A Roon Core on the LAN |
| Jellyfin | Playlists | Server URL, then **Connect with Quick Connect…**, or an API key + username |
| Emby | Playlists | Server URL + API key + username |
| Plex | Playlists | Server URL, then **Connect Plex…**, or a token |
| Lyrion Music Server | Playlists | Server URL (+ user/password if secured) |
| Subsonic | Playlists | Server URL + user + password (Navidrome, Gonic, Airsonic, …) |
| Music Assistant | Playlists, artist images where it has them | Server URL + long-lived token |

For Plex and Jellyfin, connecting works as it does in Administration: nothing
to look up or paste. Trobar tests the connection by itself once you approve
it. Pick another source, or go back, before the wizard is finished, and the
connection made here is dropped. See [Plex](../providers/plex.md#connecting)
and [Jellyfin](../providers/jellyfin.md#connecting).

Each has its own page under [Providers](../providers/index.md), including the
[Roon pairing dance](../providers/roon.md). You can switch provider later,
through [Change library source](../administration.md#changing-the-library-source):
it carries over the playlists the new provider also has, removes the old
provider's other playlists and the artist-image cache, and shows what that
touches before you confirm. Users, devices and your library
survive.

!!! note "Artist images are separate"
    Artist pictures are configured independently of the provider: set a free
    [TheAudioDB](https://www.theaudiodb.com) API key in Administration and
    pictures come from there. Without a key, the active provider and any image
    sitting in the artist's own folder act as fallbacks. See
    [API keys](../administration.md#api-keys).

### 3. Listening history (optional)

Suggestions, history playlists and auto-fit work from what each member has
listened to. There is nothing to connect here: each member adds their own
service on **Profile → Scrobbler accounts**.

| Service | What it needs |
|---|---|
| ListenBrainz | A username. No key |
| Last.fm | A username, and an API key whose owner has Last.fm Pro |
| Maloja | Self-hosted. Its address. No key to read it |
| Koito | Self-hosted. Its address, and an API key if its login gate is on |

The one field here is optional: a default Last.fm API key, used for any member
who has none of their own. It can be set later too. Since 1 December 2026,
reading from Last.fm needs a key whose owner has a Last.fm Pro subscription. See
[which source does what](../using/suggestions.md#which-listening-history-source-does-what)
and [Moving off Last.fm](../using/suggestions.md#moving-off-lastfm).

Clicking **Finish** completes setup and starts the first library scan in the
background, then takes you straight to the library — there's no separate
"scan in progress" screen to wait on. Plan for a few minutes per 10k tracks on
network storage; incremental rescans afterwards only touch changed files. More
on scanning in [Library & Selections](../using/library-selections.md).

## Running it again

In `AUTH_MODE=local`, an admin can walk through the wizard again from
**Administration → Configuration → Maintenance → Run setup again**: to move the
music folder, re-enter the library source's connection details, or set the
default Last.fm key. It starts from the current settings and saves nothing
until **Finish**; **Back to Administration** leaves at any step without
changing anything. **Test connection** tests the details as typed, without
saving them. A Plex or Jellyfin connection is shown as it is and stays: to
connect again or disconnect, use
[Administration](../administration.md#provider-connection). Changing to a different library source isn't done here: use
[Change library source](../administration.md#changing-the-library-source).
Finishing starts a library scan, as the first run does.

## Next

- [Authentication Modes](authentication.md) — pick and finish wiring up auth.
- [Providers](../providers/index.md) — connect Roon/Jellyfin/Emby/Plex/LMS/
  Subsonic, or stay on Filesystem.
- [Clients](../clients/android.md) — pair your first device.
