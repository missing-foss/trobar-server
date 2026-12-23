<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Jellyfin

The Jellyfin provider gives Trobar playlists from your Jellyfin server. Its
playlist entries are matched against your local library by artist/album/title,
the same as every other provider.

## Connecting

Under
[Administration → Provider connection](../administration.md#provider-connection)
(editable live, no restart), enter the Jellyfin URL (e.g.
`https://jellyfin.example.com`), then connect in one of two ways.
[**Change library source…**](../administration.md#changing-the-library-source)
offers both when you switch to Jellyfin. The setup wizard still takes an API
key; to use Quick Connect, connect once the source is Jellyfin.

### Quick Connect

Press **Connect with Quick Connect…**. Trobar shows a six-digit code. In any
Jellyfin app where you're signed in, open **Settings → Quick Connect** and
enter it. The card updates by itself once you approve. The code lasts ten
minutes.

- Trobar reads as the Jellyfin user who approved the code: that user's
  playlists, private ones included.
- It shows in Jellyfin as one of that user's devices, under
  **Dashboard → Devices**. Removing it there ends the connection, and so does
  a change of that user's password. The card then says the
  connection has ended. Playlists stay as they were until you connect again.
- **Disconnect** signs Trobar out of Jellyfin as well.
- **Members' own playlists are not read** while the source is connected this
  way: the token is one user's, and Trobar reads only that user's playlists
  with it. Those already synced stay as they were. To sync every member's
  playlists, use an API key instead.
- The token is stored encrypted, like the other credentials Trobar keeps, and
  never appears in the page or in a log.
- Quick Connect is on by default in Jellyfin. If an administrator has turned
  it off, the card says where to turn it back on: **Dashboard → General →
  Enable Quick Connect**.

### API key

Open **Paste an API key instead** and enter:

- **API key**: created in Jellyfin under **Dashboard → API Keys**.
- **Username**: the Jellyfin user whose playlists Trobar reads.

An API key reads every user's playlists, so it is what lets each member's own
playlists sync as theirs. Saving one replaces a Quick Connect connection, and
connecting replaces a saved key.

Either way, Trobar only reads from the library source.

## Members' own playlists

With an API key, each member's own Jellyfin playlists sync as theirs, private
to them until they share them, once Trobar knows which Jellyfin user is
theirs. Either an administrator matches them under **Administration →
Configuration**, or the member confirms it on **Profile → Streaming
accounts**, with **Add a streaming account… → Jellyfin**.

- **Confirming** uses Quick Connect, as on Administration: Profile shows a
  six-digit code, the member enters it in a Jellyfin app where they're
  signed in as themselves, under **Settings → Quick Connect**, and Profile
  updates by itself. The Jellyfin user who approved it becomes theirs.
- **Trobar keeps no key of the member's.** It signs in once, under a device
  of its own for that confirmation, to read who approved, and signs that
  out at once. Their playlists are still read with the API key.
- **One Jellyfin user per member.** A user another member already has is
  refused, and so is the user Trobar reads the library or mirrors with: its
  playlists are the household's.
- A member already matched by an administrator sees that on Profile and can
  confirm it, or another account. An administrator can still change a
  member's match; a confirmation then no longer shows.
- **Remove** forgets the member's Jellyfin user, however it was matched. At
  the next sync their playlists stop syncing as theirs.
- Profile offers this only while the library source is Jellyfin with an API
  key. Connected by Quick Connect, the source reads no member's playlists,
  so there is nothing to confirm.

Trobar *can* write to a Jellyfin server, as a **mirror target** — a separate
connection you configure yourself. Mirroring creates and updates playlists on
that server and can delete items from them. It is off until you enable it, and
never touches a playlist it did not create. When the mirror target is this
same server, each mapped member's playlists are mirrored into their own
Jellyfin account. See [Playlists](../using/playlists.md#mirroring).

## Notes

- **Give the Jellyfin library Trobar reads or mirrors into a music collection
  type.** In a library with no collection type, **10.11.11** classifies an
  `.ogg` file as video: it is absent from the audio walk the mirror index
  builds, so the track is silently left out of a mirrored playlist, and read
  back out of a playlist it arrives carrying its folder's name and no artist,
  which artist/album/title matching cannot match either. A `.flac` beside it is
  unaffected. **12.0.0** classifies the same file as audio on both paths. In a
  library typed as music the two versions agree and there is nothing to do —
  this only bites an untyped library on 10.11.

- Looking for **Emby**? It's API-near-identical to Jellyfin (Jellyfin is a
  2018 fork of Emby's server) and has its own provider — see [Emby](emby.md).
  Use that one only for an actual Emby server: the Emby provider authenticates
  with a header that **Jellyfin 12.0** ships turned off, so an Emby connection
  pointed at a default 12.0 server does not authenticate. A Jellyfin
  administrator can turn that legacy mechanism back on, so the outcome depends
  on a server setting; the advice is the same either way. This provider is
  unaffected — its own `Authorization: MediaBrowser Token="…"` authenticates
  on 10.11.11 and 12.0.0 alike.
