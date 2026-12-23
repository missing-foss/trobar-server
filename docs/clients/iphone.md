<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# iPhones in the household

**There is no Trobar app for iOS, and none is planned.**

- **It needs a Mac** and Apple's yearly developer fee just to build and
  sign it.
- **Every release goes through App Store review.**
- **iOS limits background downloads**, so an app can't keep a phone in
  sync on its own schedule, as the Android app does.
- **Files stay inside an app on iOS.** A sync client couldn't hand music to
  another player, so it would have to be the player as well.

## What works today

An iPhone can follow the household's playlists and keep them offline, with
free and open-source apps that talk to your music server directly. Trobar
[mirrors its playlists](../using/playlists.md#mirroring) into a
Subsonic-compatible server (such as Navidrome) or Jellyfin, so the iPhone
sees the same lists as everyone else.

| App | Licence | Talks to | Offline |
|---|---|---|---|
| [Amperfy](https://github.com/BLeeEZ/amperfy) | GPL-3.0 | Subsonic-compatible servers, Ampache | downloads songs for offline play |
| [Substreamer](https://github.com/ghenry22/substreamer) | GPL-3.0 | Subsonic-compatible servers | downloads albums and playlists |
| [Finamp](https://github.com/jmshrv/finamp) | MPL-2.0 | Jellyfin | downloads tracks, albums, artists, genres or the whole library |

All three are on the App Store. The "Offline" column is each app's own
description of what it downloads.

## What an iPhone doesn't get

These depend on a Trobar client on the device:

- its own selections, separate from other devices;
- a storage limit, with [auto-fit](../using/devices.md) filling it;
- [a parent managing a child's device](../using/delegation.md).
