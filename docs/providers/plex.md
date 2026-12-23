<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Plex

The Plex provider gives Trobar playlists from your Plex Media Server. Its
playlist entries are matched against your local library by artist/album/title,
the same as every other provider. Unlike Jellyfin/Subsonic, there's no
separate username to set — the token itself is already scoped to the Plex
account it belongs to.

## Connecting

Under [Administration → Provider connection](../administration.md#provider-connection),
type your Plex Media Server's base URL (e.g. `http://192.168.1.10:32400`) and
press **Connect Plex…**:

1. plex.tv opens in a new tab. Sign in there and allow **Trobar**.
2. The Administration page updates by itself. The request lasts 30 minutes;
   **Open plex.tv again** reopens the tab, and **Cancel** drops it.
3. Trobar asks plex.tv which Plex servers your account reaches. Each comes
   with its own key, and Trobar keeps **only the key to the server that
   answers at your URL**, never your Plex account's own token. If your
   account reaches several servers and none answers at the URL, the page asks
   which one has your music. An account with a single server gets that one.

Trobar then shows under the name **Trobar** in your Plex account's
**Authorized Devices**. **Disconnect** forgets the key on Trobar's side; to
take Trobar off your Plex account too, remove it there.

If Plex stops accepting the key (you removed Trobar under Authorized Devices,
or signed out of every device), the card says the connection has ended, the
bell shows the library source as disconnected, and playlists stay as they
were until you connect again. Trobar only counts the key as refused when the
server answering at your URL is the very one it was given for: a wrong URL, or
a server that doesn't answer, never ends the connection.

**Paste a Plex token instead** is still there, for a Plex server that can't
reach plex.tv: an `X-Plex-Token` for the server, found via
[Plex's own instructions](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/).
Saving a pasted token replaces a connected key, and connecting replaces a
pasted token.

[**Change library source…**](../administration.md#changing-the-library-source)
connects the same way when you switch to Plex. The setup wizard still takes a
pasted token; connect once the source is Plex.

The connected key is stored encrypted, like the other credentials Trobar
keeps, and never appears in the page or in a log.

Trobar's own copies, from [mirroring into Plex](#mirroring-into-plex), are
never read back as source playlists: they're the ones whose name ends in
`_Trobar_`.

## Members' own playlists

Each member can connect **their own Plex account** on **Profile → Streaming
accounts**, with **Add a streaming account… → Plex**, when the library source
is Plex. Their Plex playlists then sync as theirs, private to them until they
share them, like any playlist they own.

- **Connecting** works as on Administration: plex.tv opens in a new tab, the
  member signs in with their own Plex account and allows **Trobar**, and
  Profile updates by itself. Trobar asks plex.tv for that account's key to
  **this household's Plex server** (the one answering at the library
  source's URL), keeps only that key, encrypted, and never the account's own
  token.
- **Who can connect.** The account needs access to the household's server:
  its owner's account, or one the server is shared with. An account without
  it is told so. Plex Home managed users have no plex.tv sign-in of their
  own, so they can't connect, and their playlists stay out of Trobar.
- **One Plex account per member.** When the library source was connected
  with **Connect to Plex**, its account can't be a member's: its playlists
  are the household's. With a pasted token Trobar doesn't know which account
  that is, so it can't refuse it, but a member connected with it gains
  nothing: every playlist it lists is the household's.
- **What a sync does:** once the household's playlists are read, it reads
  each connected member's playlists with their key. A playlist the library's
  account also lists stays the household's, even in a sync where its tracks
  couldn't be read. When the household's listing fails, no member's is read.
- **When it ends.** If the household's server refuses a member's key,
  Profile says the connection has ended. Their playlists stay in Trobar but
  stop following Plex until they connect again. A sync that can't reach the
  server, or a library source moved to another Plex server, also leaves
  them as they are.
- **Disconnect** on Profile forgets the key; the member's Plex playlists leave
  Trobar at the next sync. To remove Trobar from the Plex account too, use
  Authorized Devices there.
- **Mirror copies** of a member's playlists are still written with the
  mirror target's own token, into that account.

## Mirroring into Plex

Any Trobar playlist can be mirrored into a Plex Media Server as a Plex music
playlist, kept up to date on every playlist sync like the
[other mirror targets](../using/playlists.md#mirroring).

- **Set it up** under Administration → Configuration → Playlist mirroring:
  type the **Plex mirror-target URL** and press **Connect Plex…**, as for
  [the library source](#connecting): Trobar keeps only the key to the server
  the copies go to, and asks which one when your account reaches several and
  none answers at the URL. **Paste a Plex token instead** is there too. It is
  its own connection, separate from the library source's even when both
  point at the same server: connecting, disconnecting or pasting on one
  leaves the other as it was.
- **When Plex stops accepting the key**, the card says so, and each mirrored
  playlist shows that no Plex mirror target is set until you connect again.
  The copies already in Plex stay as they are.
- **To stop mirroring to it entirely**, press **Disconnect**, then clear the
  URL and save. While it is connected, clearing the URL alone is refused.
- **Whose playlists.** A Plex playlist belongs to the account whose token is
  used, so that is where the copies land: the account that allowed Trobar,
  or the pasted token's. A Plex Home managed user's token
  would put them in that user's playlists; that case hasn't been tested
  here, since only plex.tv issues those tokens.
- **Which tracks.** A track is found in Plex by its last two folders and its
  file name (the two music roots differ: `/music/…` in Plex's container,
  something else in Trobar's), then by artist, album and title. Tracks Plex
  doesn't have are left out of the copy. If none of a playlist's tracks are
  in Plex, nothing is written and the playlist shows why.
- **What Plex does with it.** A Plex playlist holds a track at most once, so
  a Trobar playlist that repeats a track is mirrored with its first
  occurrence. Plex accepts a track it doesn't have without an error, so
  every write is checked by reading the copy back; a difference shows as an
  error on the playlist, never as a clean write.
- **Name and summary.** The copy is named after the playlist, with
  `_Trobar_` at the end, and its summary says how many of its tracks are
  present. Renaming the playlist renames the copy.
- **Removed in Plex.** A copy deleted in Plex is recreated on the next sync.
  A copy Plex can't read for a moment (an error, or no answer) is left
  alone, and nothing is written until it answers again.
- **Stopping.** Turning the mirror off deletes the copy.

Verified against Plex Media Server **1.43.4**.
