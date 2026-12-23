<!--
SPDX-FileCopyrightText: 2026 missing-foss

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# The README's demo loop

`docs/screenshots/demo-loop.webp`, at the top of the README and of the docs
site's home page: about 24 seconds, 1280×720, an animated WebP that loops.
Everything in it comes from the showcase library (`dev/README.md`), so it
holds no real artist, cover or playlist name.

It is built in three parts, so it can be redone when the UI changes.

## 1. The web stills (scripted)

Start the showcase server and log in once as its admin, with a phone enrolled
as **Pixel 6** and no selections yet. Then, with the repository's own
`node_modules`:

```bash
B=<server URL> TROBAR_DEMO_USER=<admin> TROBAR_DEMO_PASSWORD=<password> \
OUT=<dir> node dev/demo-loop/web.mjs
```

It sends the album **Polaroid Hearts** and the playlist **Kitchen Dancing** to
Pixel 6, through "Sync to…", and writes `w01`…`w09` and `phone-frame.png` to
`OUT`. The showcase's files are silent, so every size would read 0.0 GB: the
script hides the dialog's space line for these stills.

## 2. The phone takes (by hand, on the emulator)

Book the heavy slot, and use a Pixel 6 emulator image in the **light** theme,
paired as Pixel 6 with an empty sync folder. With `adb`, at 1080×2400:

- `sync.mp4`: Settings, then **Sync now**, recorded with `screenrecord` from
  just before the tap until "Last sync: now" (the stitch uses seconds 1.5 to
  10.5);
- `files.png`: the sync folder in the Files app;
- `play.mp4` and `play-last.png`: **airplane mode on**, the album open in a
  music player that reads the sync folder (Auxio, from F-Droid, for this one),
  Play pressed about a second in, and a screenshot at the end. The status
  bar's own icons show airplane mode, so leave the system demo mode off, and
  set the clock to 9:41 instead.

Put airplane mode and automatic time back afterwards.

## 3. The stitch

```bash
dev/demo-loop/stitch.sh <web dir> <phone dir> docs/screenshots/demo-loop.webp
```

It needs ffmpeg with libwebp and the DejaVu fonts. Each web step is held about
1.5 seconds; the phone is drawn in an outline beside the web; each part has a
caption ("Trobar — web", "Trobar app — on the phone", "Any music player — here
Auxio, offline"); it ends on the status bar's airplane icon, enlarged. Keep the
result at 5 MB or less, which GitHub renders inline.
