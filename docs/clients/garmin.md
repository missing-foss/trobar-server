<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Garmin watch app

For Garmin smartwatches with onboard music storage. Source and releases:
[trobar-garmin](https://github.com/missing-foss/trobar-garmin). Unlike the
Android and Desktop clients, this one doesn't have its own screen — it plugs
into the watch's **native Music player** (the same place the Spotify/Deezer
tiles live), supplying pairing, sync, and content.

## Status

**[On the Connect IQ Store](https://apps.garmin.com/apps/2fd2b5a1-4320-47c0-9ab6-178426ebb966)**,
free, in every country. Only one watch is supported today: the fēnix 5 Plus. Other watches would need onboard music
storage too, as Connect IQ's Audio Content Provider category, which this app
uses, only runs on those.

Own a different Music-capable watch? Open a
[**Request watch model support**](https://github.com/missing-foss/trobar-garmin/issues/new?template=watch_model_request.yml)
issue. What gets a model supported is someone who has that watch, installs a
test build on it, and confirms that pairing, syncing and playing all work.

## Install

Install **[Trobar from the Connect IQ Store](https://apps.garmin.com/apps/2fd2b5a1-4320-47c0-9ab6-178426ebb966)**,
on that page or in the Connect IQ app on your phone. Updates come from the Store too.

To install a file from GitHub instead, see [Without the Store](#without-the-store).

## Pair

There's no keyboard on the watch. The app reads two settings, the **server
URL** and a short **pairing code**, and the watch exchanges the code for its
own device credentials the next time it syncs over its own Wi-Fi.

1. **Get a pairing code.** In the trobar-server web UI, create the device:
   **Devices → Add device**, choose the type, then **Generate pairing code**
   (see [Clients overview → device tokens](index.md#device-tokens)). The watch
   can't scan the QR code: you need the server URL and the code. The code is
   valid for **20 minutes** and works once. It's used at the watch's next
   sync, not when you type it.
2. **Enter both in Garmin Connect** on your phone, in Trobar's settings:
   **Server URL** and **Pairing Code**. Garmin Connect passes them to the
   watch.
3. **Let the watch sync** on its own Wi-Fi within those 20 minutes (see
   [Wi-Fi requirements](#wi-fi-requirements)). When you leave Trobar's status
   screen in the Music app, Garmin offers to sync.

Open Trobar in the watch's Music app to see the outcome. **"Paired: *device
name*"** means it worked. **"Pairing failed: Invalid or expired code"** means
the settings arrived but the code had expired or was already used: repeat
with a fresh code. **"Pairing failed: Network error"** means the watch
couldn't reach the server during its sync: check the server URL and the
watch's Wi-Fi. If it still says **"Enter server + code in the Garmin
Connect app"**, the settings haven't reached the watch, or it can't use the
server URL (it must start with `http://` or `https://`): check the URL, and
that the watch is connected to your phone.

### Pairing again

A paired watch ignores a new code. To pair it again (to another server, or
after its device was deleted in the web UI), open Trobar in the Music app,
press **Menu** (hold **Up**), choose **Forget pairing**, then follow the
steps above with a new code.

## Wi-Fi requirements

Both pairing and sync happen over the watch's **own** Wi-Fi (not the phone's),
so if either one silently never triggers, check the access point before
anything else:

- **2.4 GHz only, channels 1–11.** Every Music-capable fēnix (5 Plus through
  8) has 2.4 GHz-only Wi-Fi — 5 GHz networks aren't visible to the watch at
  all. Channel 12/13 (common in Europe) isn't supported either.
- **WPA2-PSK only.** WPA3-only or mixed WPA2/WPA3 mode often fails; 802.1x
  enterprise isn't supported. Force WPA2-PSK on the network the watch uses.
- **No band-steering.** If your 2.4 GHz and 5 GHz bands share one SSID, split
  them — the watch chokes on this regularly.
- **No hidden SSIDs**, and a password of at least 8 characters.

## Transcode format

The watch has no FLAC or other lossless decoding, so a `watch`-type device
that doesn't specify a format is automatically created on the lowest MP3
tier rather than left on "original" — there's nothing to set before your
first sync. You can still raise the tier yourself in the web UI (device →
Edit) if you want better quality at the cost of more transcoding. See
[Devices & Storage](../using/devices.md#per-device-options).

## When it syncs

The watch syncs on its own, over its own Wi-Fi, when its system asks Trobar
whether a sync is needed. Trobar says yes once **6 hours** (by default) have
passed since its last successful sync, to spare the battery, and at the next
chance after a sync that failed. The **Minimum time between syncs** setting in
the app's settings in Garmin Connect changes that ("None: every chance", 1, 3,
6, 12 or 24 hours).

To sync **now**, open Trobar in the Music app and leave its status screen:
Garmin offers to sync. The minimum time applies to that sync too: if the last
good one was more recent, it ends at once with "Music sync completed" and does
nothing. For every sync you start to run, choose **None: every chance**.

## What syncs

Any combination of selections can be assigned, the same as other devices —
see the same [selections matrix](../using/library-selections.md) used
elsewhere. The watch plays either **one playlist** or **everything**, whichever
you choose under **Play** in the device's settings. Everything is a single
queue, not separate browsable playlists: assigned playlists come first, in their own order, then any
remaining tracks (album/artist/track selections) sorted by path.

## Playback

Once synced, the music shows up as a source inside the watch's own Music app
— Trobar doesn't add a second player UI on top, it plugs into the same
screens Spotify/Deezer use:

1. Open the Music app and select **Trobar** from the source list. You'll see
   a status screen ("Paired: *device name*", or an error if something's
   wrong). If you've already synced something, you'll also see a
   **"Press Select to play"** hint. If it's missing, there's nothing on the
   watch yet — assign something in the web UI and let it sync first.
2. Press **Select** (the upper-right button) to start playback. This hands
   off to the watch's native player — from here it's the same controls as
   any other music source: Select play/pauses, the **Down** button skips to
   the next track, and holding the **Up** button opens more controls
   (including switching to a different music source). Back from any of
   these screens returns you to Trobar's own status screen.
3. Connecting Bluetooth headphones while a source is active can also
   auto-resume playback on its own, without going through the source list
   at all.

### No album covers

The fēnix 5 Plus shows no album covers for Trobar's music. Its player takes a
cover only as an image that Garmin's servers prepared, and they can't reach a
Trobar server on your network. It also ignores the covers inside the music
files. Both were tested on the watch.

## Replacing this watch

The watch can't hold enough storage to recover a server database loss on its
own, but a broken or replaced watch is still recoverable server-side — see
[Device loss, replacement & migration](../using/device-recovery.md) for both
that limitation and the transfer that does cover a watch swap.

## Without the Store

Each [release on GitHub](https://github.com/missing-foss/trobar-garmin/releases/latest)
also has the app as a file, `trobar-garmin.prg`, built for the fēnix 5 Plus. It
doesn't update itself, and **Garmin Connect can't pair it**: it shows an app's
settings only when the app came from the Store. Choose this only if you can't
use the Store.

### Copy the file to the watch

1. Download `trobar-garmin.prg` from the
   [latest release](https://github.com/missing-foss/trobar-garmin/releases/latest).
2. Connect the watch to your computer over USB — it mounts as a mass-storage
   device.
3. Copy the `.prg` file into the `GARMIN/APPS` folder on the watch.
4. Disconnect. The watch picks up new apps in that folder on its own.

This is Garmin's standard non-Store sideload path, not something specific to
Trobar — see
[Garmin's own developer docs](https://developer.garmin.com/connect-iq/connect-iq-basics/)
if a step doesn't match what you see (device firmware varies).

!!! tip "Linux: use gMTP"
    Plain CLI tools (`gio copy`, `jmtpfs`, `mtp-sendfile`) can fail with a
    `libmtp` "could not send object info" error on some setups. **gMTP**
    (a dedicated MTP client) is the reliable way to copy the `.prg` file
    over on Linux.

### Check a download

The Store checks what it installs, so this is only for a file from GitHub. It's
optional: it tells you that the file you have is the one that was released.

Download `SHA256SUMS` from the same release into the same folder, then run:

```
sha256sum -c --ignore-missing SHA256SUMS
```

It checks the files that are there, and each must print `OK`. If one doesn't,
don't use it.

Every release is signed with the same key. Its fingerprint, the SHA-256 of the
public key, is in the
[trobar-garmin README](https://github.com/missing-foss/trobar-garmin#without-the-store).

### Pair a copied app

The settings reach the watch as a **settings file** copied over USB.

!!! warning "Not yet confirmed on a watch"
    These steps follow how the Connect IQ simulator stores an app's settings.
    Nobody has confirmed them on a watch.

You need the Connect IQ SDK's simulator, running **the same build** you
sideloaded.

1. **Get everything ready first.** The pairing code is valid for **20
   minutes** and works once. It's used at the watch's next sync, not when you
   copy the file.
2. Start the app in the simulator on `fenix5plus`.
3. In the trobar-server web UI, create the device: as in
   [Pair](#pair). Note the server URL and the code; the QR code isn't used
   here.
4. In the simulator, open **File → Edit Persistent Storage → Edit
   Application.Properties data**, set `serverUrl` and `enrollCode`, and send
   them to the simulator.
5. Find the `.SET` file the simulator wrote: it's named after the app's
   `.PRG`, in a `GARMIN/APPS/SETTINGS` folder under the simulator's
   temporary directory.
6. Connect the watch over USB and copy that file into `GARMIN/APPS/SETTINGS/`,
   **under the same base name as the Trobar `.prg` on the watch**. Check
   whether the `.prg` is in `GARMIN/APPS/` or `GARMIN/APPS/MEDIA/`; the
   simulator keeps an audio app in `MEDIA/`. Disconnect.
7. Let the watch sync on its own Wi-Fi within those 20 minutes (see
   [Wi-Fi requirements](#wi-fi-requirements)).
