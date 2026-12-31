<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Home Assistant Integration

[trobar-ha](https://github.com/missing-foss/trobar-ha) shows in Home Assistant
whether each phone, card and watch has its music, and lets you automate on it.
It doesn't sync or play music itself, so it adds no media player. For the apps
that do the syncing, see [Clients](../clients/index.md).

It creates one Home Assistant device for each Trobar device, and one for the
server. It asks the server for news every 5 minutes; the integration's
**Configure** button sets this, from 1 to 60.

## Each device

| Sensor | What it says |
|---|---|
| **Pending tracks** | how many tracks are to be copied to it |
| **Last synced** | when it last finished a sync |
| **Free space**, **Total space** | the space on it |
| **Unknown tracks** | how many files on it Trobar doesn't recognize |
| **Playlists** | how many it has |
| **Owner** | whose device it is |

Space comes from the device's last report. A watch doesn't report it.

The **Playlists** sensor gives, as attributes, each playlist's title and how much
of it is in the library. It lists at most 100 playlists; the count is always
exact. A private playlist is listed without its title, with `private: true`: the
server never sends its name.

## The server

| Entity | What it says |
|---|---|
| **Reachable** | whether Trobar answers; the one entity that stays available when it doesn't |
| **Scan running**, **Last scan** | whether a scan is running, and when the last one was |
| **Tracks**, **Library size**, **Version** | the library and the server |
| **Playlists**, **Playlists with gaps** | how many, and how many have entries not found in the library that nobody has excluded or accepted |
| **Playlist sources problem**, **Failing playlist sources** | whether a place playlists are read from keeps failing, and how many; the list is in the attributes |
| **Mirror problem**, **Mirrors failing** | the same for the playlists Trobar copies to another server |
| **Scan library**, **Sync playlists** | two buttons that do it now |

A playlist source counts as failing after 3 failed syncs in a row, over at least
12 hours, so one bad night doesn't alert anyone.

## Automations

In the automation editor, each Trobar device offers the trigger **finished
syncing**. For the rest, use Home Assistant's own triggers:

| To know that | Use |
|---|---|
| a device is almost full | a numeric state trigger on **Free space** |
| a device has tracks to copy | a numeric state trigger on **Pending tracks** |
| a device hasn't synced for some days | a template trigger on **Last synced** |

Two actions do what the buttons do, and answer whether they started. They don't
when one is already running.

- **`trobar.scan_library`** looks for new music. Its `force` option reads every
  file again, not only the ones changed since the last scan.
- **`trobar.sync_playlists`** reads the playlists.

## Installation

Follow the integration's
[installation steps](https://github.com/missing-foss/trobar-ha#installation);
they differ with your version of Home Assistant. The token comes from
**Profile → Integrations** in Trobar's web UI. Only an **admin** sees that tab,
because only an admin can make one. It covers the readings and the two actions,
nothing else.

## Which server version

Server **2.18.0 or later** has everything. With an older one, what it can't
answer is left out, and **Settings → Repairs** in Home Assistant says what and
why.

| For | Trobar server |
|---|---|
| the playlists and the playlist sources | 2.18.0 |
| the playlist copies | 2.12.0 |
| the server's device and the button that looks for new music | 2.9.0 |
| the devices | 2.8.1 |

On 2.8.1, any member can make a token. Upgrading to 2.9.0 or later revokes the
ones an admin didn't make: see the
[upgrade notes](../operations/upgrading.md#integration-tokens-minted-by-non-admins-are-revoked-290).

Home Assistant itself must be **2026.3.1 or later**.

## For developers

Everything the integration does goes through the
[Integration API](integration-api.md): its routes, field shapes, null handling
and rate limit are documented there, whatever the client.

Source, releases (tag `vX.Y.Z`) and the issue tracker are in
[trobar-ha](https://github.com/missing-foss/trobar-ha). Its `CONTRIBUTING.md`
covers local development.
