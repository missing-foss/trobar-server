<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Suggestions

The **Suggestions** tab proposes music to sync, drawn from three sources and
each filtered down to what's **actually in your library and not already synced
everywhere**:

- **Recently added** to the library.
- **Top-played** (from Last.fm, ListenBrainz and/or Maloja).
- **Recently-played** (from Last.fm, ListenBrainz and/or Maloja).

Suggestions work regardless of your library provider — including on
[Filesystem](../providers/filesystem.md) — because listening data comes from
Last.fm/ListenBrainz/Maloja, plays kept from your own devices while you have
that switched on, and your own library, not from the provider. With more than one set up, their suggestions
merge, one copy per album.

**Most played over** sets the period top-played draws on: the last 7 days,
month, 3 months, 6 months (the default), year, or all time. The home
**Most played** widget has the same control; the choice is remembered in your
browser and shared by both. Each period is the last that many days: from
ListenBrainz, Trobar counts your listens of those days itself, since its own
statistics cover calendar months and years instead; only **all time** comes
from its statistics. About 200,000 listens in the period is the most Trobar
reads; past that, ListenBrainz shows as not answering.

**Plays from your devices** are one of those sources, if you want them. Turn on
**Keep plays from my devices** on your Profile, and what your devices report feeds
your own Suggestions and Most played. With it off, stored plays stay stored but
aren't used, until you delete them. Nothing is kept unless you turn it on.

**When a source doesn't answer**, the tab says so above what the others found
("Last.fm didn't answer, so its most-played albums are missing below"), with
**Retry**. If nothing is left to show, the notice takes the place of the
empty grid, so an outage never reads as "nothing played". **Refresh** and
**Retry** also refresh the source dots at the top of the page.

What the services answer is kept for five minutes, so moving between tabs
doesn't wait on them each time; **Refresh** and **Retry** always ask them
again. A source that didn't answer isn't kept: the next look asks it again.
Which albums are already on your devices is worked out fresh every time.

## Which listening-history source does what

Each source is set on your Profile. With more than one, each feature merges
what they answer. **Not yet** means Trobar can't do it with that source today;
the [changelog](https://github.com/missing-foss/trobar-server/blob/main/CHANGELOG.md)
says when that changes.

| | Last.fm | ListenBrainz | Maloja | Koito |
|---|---|---|---|---|
| Rule playlists: Most played, Played lately | yes | yes | yes | yes |
| Rule playlists: Forgotten favourites | yes | yes | yes | yes |
| Suggestions: top-played and recently-played | yes | yes | yes | yes |
| Most played chart | yes | yes | yes | yes |
| A device's auto-fit | yes | yes | yes | yes |
| Similar artists on an artist page | yes | yes, once an admin turns it on | no | no |
| Sending your devices' plays to it | yes | yes | yes | no (a scrobbler can) |
| Album art | Last.fm's | Cover Art Archive's for top-played, else your library's | your library's | your library's |
| To read it | username, and a key whose owner has Last.fm Pro (yours or this server's) | username | its URL | its URL, and with its login gate on your Koito API key |
| To send to it | **Connect Last.fm**, once an admin has set it up | a token from your ListenBrainz account | a Maloja API key | |
| Self-hosted | no ([Libre.fm](#pointing-at-self-hosted-services) is compatible) | the public service, or your own | yes | yes |

**Plays from your devices** count too, wherever they're kept (see above):
they feed Suggestions, Most played and auto-fit beside these four.

## Reading and sending listening history

Trobar reads your listening history from these services. It sends to them only
if you ask it to, and only from your own devices' plays: keep plays from your
devices, then turn on **Also send my plays to** for Maloja, ListenBrainz or
Last.fm on your Profile. Last.fm needs **Connect Last.fm** first, once an admin
has set it up. Each is a switch of its own, off until you turn it on. It sends
plays from then on, once each, and never your older history. Turn off keeping
plays and sending stops too.

Each user can set a personal Last.fm key in their profile. A user without one
uses the admin's
[**Default Last.fm API key**](../administration.md#api-keys), and, if that
is empty too, the deployment's `LASTFM_API_KEY` environment variable.

## Last.fm keys need Last.fm Pro

Since 1 December 2026, Last.fm lets an API key read only when the key's owner
has a Last.fm Pro subscription. It is the key's owner who needs Pro, not the
person whose history is read. Trobar uses three Last.fm keys:

- your own key, set on your Profile: it reads, so it needs Pro;
- the admin's **Default Last.fm API key**, used when you have none: it reads
  too, so it needs Pro;
- the admin's **Last.fm API account for sending plays**, which connects your
  Last.fm account and sends plays to it: it works without Pro. Only creating
  a new key takes a Pro account, and the key goes on sending after that
  subscription ends.

So a Pro subscription on the admin's default key keeps reading working for
everyone who leaves their own key empty.

**When Last.fm refuses a key,** Trobar says whose key it was, wherever you
would otherwise read "didn't answer": the Last.fm dot at the top of the page,
Suggestions, Most played, an artist's similar artists, a device's auto-fit,
the rule-playlist dialog, and your Profile when you connect Last.fm or send
plays to it. If your own key is refused and this server's still works,
Trobar uses this server's key instead, and your Profile says so. A refused
key is tried again after six hours, and at once when you change it.

**ListenBrainz needs no developer key:** reading needs only your username,
and sending plays a token from your ListenBrainz account. It can import a
Last.fm history; see ListenBrainz's own pages for what its importer covers.
Maloja and Koito, below, are self-hosted alternatives.

**Similar artists** on an artist page come from ListenBrainz first, once an
admin turns on *Ask ListenBrainz for similar artists* (Administration ›
Listening › Similar artists; off by default), and from Last.fm otherwise,
where a working key exists. ListenBrainz knows an artist by its MusicBrainz
id. Most tagged music carries it; for an artist whose tags don't, a second
switch, under the first, lets Trobar ask musicbrainz.org once per artist.
Without an id, or with both sources silent, the page says why there are
none.

## Moving off Last.fm

**What stops without Last.fm Pro:** reading Last.fm for suggestions, Most
played, auto-fit and rule playlists, and similar artists on an artist page.
Each place says the key was refused and whose it was, as described above.
Connecting your account and sending plays to it go on.

**What takes over** (see the table above):

- **ListenBrainz** reads as much as Last.fm did, similar artists included once
  an admin turns them on, and needs no key: a username to read, a token to
  send.
- **Maloja** and **Koito** keep your history on your own server. Maloja does
  everything ListenBrainz does here, sending included. Koito feeds the same
  lists, and is read only.

**Bring your history along before you delete your Last.fm account.**
ListenBrainz imports a Last.fm history by fetching it from Last.fm, so it
needs the account, and its plays, to still be there. In ListenBrainz, go to
Settings, **Connect services**, and connect Last.fm; first turn off **Hide
recent listening information** in Last.fm's privacy settings, as
ListenBrainz asks. Once the account is gone, that history can't be fetched
from anywhere.

- [ListenBrainz: connect services](https://listenbrainz.org/settings/music-services/details/)
  (signed in), which imports a Last.fm history and keeps following new plays.
- **Maloja** imports a Last.fm export file copied into its import folder;
  see [its README](https://github.com/krateng/maloja#data) for the export
  it accepts.
- **Koito** lists Last.fm among the histories it imports; see
  [its importing guide](https://koito.io/guides/importing/).

Then set the new source on your Profile, and, for your devices' plays, turn on
**Also send my plays to** for it.

## Pointing at self-hosted services

Two [Administration](../administration.md#listening-history-sources) fields let
you redirect the reads to a self-hosted alternative, live, no restart:

- **Last.fm API base URL** — **Libre.fm** is the closest drop-in (a genuinely
  Last.fm-API-compatible free-software alternative; test after switching).
  Don't point it at Maloja, whose Last.fm-compatible endpoints only accept
  scrobbles: Maloja has a source of its own, below.
- **ListenBrainz API base URL** — self-hosted ListenBrainz is the same software
  as the public instance, so just the URL changes.

Leave either blank to use the default (the real service, or an
`LASTFM_API_BASE` / `LISTENBRAINZ_API_BASE` env var if your deployment sets
one).

## Maloja

[Maloja](https://github.com/krateng/maloja) is a self-hosted scrobble server,
and a listening-history source of its own here, beside Last.fm and
ListenBrainz: its history feeds top-played and recently-played suggestions
and the most-played chart, alone or merged with the other two.

- **Set it up** on your **Profile**, under Scrobbler accounts: **Add a
  scrobbler account… → Maloja**, then **Maloja URL**,
  the address of your Maloja including its port (42010 by default), e.g.
  `http://192.168.1.10:42010`. Maloja serves its history without an API key,
  so the URL is all it needs. It is per user, since one Maloja instance holds
  one person's history.
- **Which addresses work.** LAN addresses (`10.x`, `172.16`–`172.31`,
  `192.168.x`, and IPv6 `fc00::/7`) and public ones do. Any user of the
  server can enter one, so any user can make the server send requests into
  your LAN: worth knowing on an install shared by several households.
  Addresses that only the server itself can reach are refused: loopback
  (`127.x`, `::1`, `localhost`), link-local (`169.254.x`, `fe80::`, which
  includes cloud metadata services), the unspecified address (`0.0.0.0`,
  `::`) and multicast. That applies when the URL is saved, and again on
  every request, to the address actually connected to, so a hostname that
  later resolves to one of them stops working (a log line says which kind,
  without the URL). Redirects are not followed. If Maloja runs on the same
  machine as Trobar, use that machine's LAN address rather than
  `localhost`.
- **multi-scrobbler** setups work through it: multi-scrobbler relays plays
  from your players to Maloja (and elsewhere) and keeps no history itself, so
  point Trobar at the Maloja it feeds.
- **Matching.** Maloja carries no MusicBrainz ids, so albums match your
  library by artist and album name. Maloja splits artist credits
  ("Cinder & Ash" becomes "Ash" and "Cinder", "A feat. B" two artists);
  Trobar compares the set of names, so such an album still matches your
  library's tags.
- **Covers** are your library's own, as for the other sources.

Verified against Maloja **3.2.6**. Earlier versions have not been tested.

## Koito

[Koito](https://github.com/gabehf/Koito) is another self-hosted scrobble
server. Trobar reads it for
[history-rule playlists](playlists.md#from-your-listening-history),
Suggestions (top-played and recently-played), the Most played chart and a
device's auto-fit, as it reads Maloja.

- **Set it up** on your **Profile**, under Scrobbler accounts: **Add a
  scrobbler account… → Koito**, then **Koito URL**,
  the address of your Koito including its port, e.g.
  `http://192.168.1.10:4110`. It is per user, like the Maloja URL, and the
  same addresses work or are refused.
- **With its login gate on.** A default Koito is read without an account. If
  yours has its login gate turned on, every anonymous read is refused, and
  the Profile says so under the URL: add your **Koito API key** below it.
  Create one in Koito under **Settings → API Keys**. Trobar sends it with
  each read, keeps it encrypted, and never shows it again; if Koito refuses
  it, the Profile says so. Trobar never asks for your Koito password.
- **Read only.** Trobar never sends plays to Koito.
- **Matching** works as for Maloja: Koito splits artist credits too, and
  Trobar compares the set of names.

Verified against Koito **v0.3.2** (its container image of June 2026). Koito is still
changing quickly, so a later release may change what Trobar can read.
