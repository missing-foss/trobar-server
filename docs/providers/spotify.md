<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Spotify

!!! warning "Experimental — off by default"
    The Spotify provider is implemented and unit-tested, but **not yet confirmed
    end-to-end against a live account** — verifying it needs a Spotify
    **Premium** account (see the limits below), which we don't have in-house.
    Because of that, it sits behind an **Enable Spotify** toggle in
    [Administration → Configuration](../administration.md) — off by default for
    a new install, and left on automatically for an existing one that already
    has Spotify credentials configured (upgrading never silently disconnects a
    working setup). While it's off, the whole feature is hidden from Profile
    and the connect/callback/disconnect routes all refuse. If you turn it on
    and try it, please share sanitized API payloads — or just a comment saying
    a sync worked — on
 [](https://github.com/missing-foss/trobar-server/issues/146) so
    the response shapes can be confirmed and this warning can come down.

Same per-user model as [Tidal](tidal.md): each member connects their own account
from **Profile → Streaming accounts**, with **Add a streaming account… →
Spotify**; the admin registers
the OAuth app once and enables the feature.

To bring in someone else's **public** playlist, no account is needed: paste
its link instead. See [Spotify links](spotify-links.md). That works only on a
server with no Spotify app: setting the app up turns the links off and
removes those already added, with their playlists.

## Admin: register the OAuth app (once)

1. Register an app at [developer.spotify.com](https://developer.spotify.com).
2. Set the redirect URI to `https://<your-domain>/profile/spotify/callback` — it
   must match **exactly**.
3. Enter the **Client ID** and **Client secret**, and check **Enable Spotify**,
   under [Administration → Configuration](../administration.md). Trobar requests
 the read-only `playlist-read-private` and `playlist-read-collaborative`
   scopes.
4. Saving them removes every [Spotify playlist link](spotify-links.md) the
   members added, and their playlists, devices and mirrors included. Each
   member who lost one is told once. Spotify's developer terms, which the
   app's registration accepted, don't allow reading playlists that way.
   While there are any, the Spotify card says under the credentials how many
   links and playlists saving removes, and Save asks you to confirm with the
   same numbers before anything is written.

## Your Spotify account, from Profile

Once connected, your playlists sync like any other source's. Each Spotify
playlist row has a Spotify icon that opens it in Spotify, and so does
**Open in Spotify** on the playlist's page.

### Connections last 6 months

Spotify ends every connection 6 months after you authorised it, and
syncing doesn't extend it. Trobar keeps the date you connected, so:

- from 14 days before the end, the bell and the Spotify card say by which
  date to reconnect, and **Reconnect Spotify** starts a fresh 6 months;
- a connection made before Trobar kept that date asks you to reconnect
  once, so the date becomes known;
- when Spotify ends the connection, or refuses it because you removed
  Trobar from your Spotify account, the card says when, and your Spotify
  playlists are deleted 5 days later unless you reconnect first.
  **Keep copies of my playlists…** still works during those 5 days.

### Disconnecting

**Disconnect** is on the Spotify card whenever you are connected, even
while the admin has the Enable Spotify switch off. Trobar stops reading
your account at once and deletes what it read from Spotify, as Spotify's
developer terms require: your Spotify playlists here, their copies on your
devices, and their mirrors. It doesn't remove Trobar from your Spotify
account: use **Manage apps** in your Spotify account settings for that.

Before deleting, the dialog offers to keep copies of the playlists you
made (see below). Playlists you follow but didn't make are deleted either
way.

### Keep a copy

Spotify's terms let you move **your own** playlists to another service.
**Keep a copy…**, in a Spotify playlist's actions, makes a Trobar playlist
of your own from it; **Keep copies of my playlists…**, on the Spotify card,
does it for every playlist you made. A copy has the same title and the
tracks found in your library. Tracks not in your library are either kept
as missing entries (artist and title only) or left out: you choose. A copy
keeps no Spotify ids, covers or links, and Spotify's changes no longer
reach it. It is yours like any playlist made in Trobar.

Kept while connected, a copy sits beside the Spotify playlist, which goes
on syncing until you disconnect. Kept at **Disconnect**, each of your
playlists becomes its copy in place, so it stays on your devices and in
your mirrors.

Only playlists your linked Spotify account made are offered. Playlists you
follow are someone else's and aren't copied, and a playlist Trobar hasn't
yet read the maker of can be kept after the next playlist sync.
For the same reason, only playlists you made can be
[mirrored](../using/playlists.md).

## Spotify's limits

These bite self-hosters, and none is Trobar's to lift:

- An app on Spotify's **Personal** tier serves at most **5 users**. Apps
  that were in Development Mode are on it now.
- More users need the **Business** tier. Spotify takes applications only
  from registered companies or organisations with a public product, and
  verifies the business (KYB) first. A household server stays on the
  Personal tier.
- The person who **registers** the app needs Spotify **Premium** for it to
  function at all (the members who link their accounts do not).
- Every member reconnects every 6 months (see above).
- Spotify counts its API quota per developer account, across all of that
  account's apps. When Spotify says the quota is used up, Trobar stops
  asking for the rest of that sync, and the source's line says
  *"Spotify's quota for this app is used up"*. The next sync tries again.
