#!/bin/sh
# SPDX-FileCopyrightText: 2026 missing-foss
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Stitches the README's demo loop: the web stills, then the web beside the
# phone in an outline, with a caption on each part, ending on a zoom of the
# phone's status bar (airplane mode on). Needs ffmpeg with libwebp and the
# DejaVu fonts.
#
#   stitch.sh WEB_DIR PHONE_DIR OUT.webp
#
# WEB_DIR is web.mjs's output (w01..w09 and phone-frame.png). PHONE_DIR holds
# the phone's takes, 1080x2400 (see README.md): sync.mp4, files.png, play.mp4
# and play-last.png.
set -e
WEB=$1 PHONE=$2 OUT=$3
[ -n "$OUT" ] || { echo "usage: stitch.sh WEB_DIR PHONE_DIR OUT.webp" >&2; exit 2; }
T=$(mktemp -d)
trap 'rm -r "$T"' EXIT
BG=0xF9EFDF
F=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf
ENC="-c:v libx264 -crf 12 -pix_fmt yuv420p -r 10"
printf '%s' 'Trobar — web' > "$T/web.txt"
printf '%s' 'Trobar app — on the phone' > "$T/app.txt"
printf '%s' 'Any music player — here Auxio, offline' > "$T/player.txt"

# A caption pill, in the band above the picture: $1 text file, $2 x, $3 y.
cap() { echo "drawtext=fontfile=$F:textfile=$1:fontsize=22:fontcolor=0xF9EFDF:box=1:boxcolor=0xA83250:boxborderw=10:x=$2:y=$3"; }
# A web still, full width: $1 png, $2 seconds, $3 out.
still() {
  ffmpeg -v error -y -loop 1 -t "$2" -i "$1" -vf "scale=1280:668:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:52+(668-ih)/2:color=$BG,setsar=1,$(cap "$T/web.txt" 22 8)" $ENC "$3"
}
# The web on the left, the phone in its outline on the right: $1 left png,
# $2 phone input args, $3 phone filter, $4 seconds, $5 caption, $6 out,
# $7 the left caption filter (default: the web one).
side() {
  LCAP=${7:-$(cap "$T/web.txt" 22 8)}
  ffmpeg -v error -y -loop 1 -t "$4" -i "$1" $2 -i "$WEB/phone-frame.png" -filter_complex "
   color=c=$BG:s=1280x720:d=$4:r=10[bg];
   [0]scale=920:668:force_original_aspect_ratio=decrease,pad=920:720:(ow-iw)/2:52+(668-ih)/2:color=$BG,setsar=1,$LCAP[l];
   [1]$3,scale=278:618,setsar=1,fps=10,trim=duration=$4,setpts=PTS-STARTPTS[ph];
   [2]scale=300:640[fr];
   [bg][l]overlay=0:0[a];[a][ph]overlay=941:77[b];[b][fr]overlay=930:66:shortest=0,$(cap "$5" 'w-tw-22' 8),trim=duration=$4[out]" -map '[out]' $ENC "$6"
}

# 1. The library: an album, for the phone.
still "$WEB/w01_artist.png" 1.5 "$T/01.mp4"
still "$WEB/w02_album.png" 1.5 "$T/02.mp4"
still "$WEB/w03_album_ticked.png" 1.5 "$T/03.mp4"
still "$WEB/w04_album_queued.png" 1.5 "$T/04.mp4"
# 2. A playlist, the second example, shorter.
still "$WEB/w05_row.png" 1.3 "$T/05.mp4"
still "$WEB/w08_ticked.png" 1.3 "$T/06.mp4"
still "$WEB/w09_queued.png" 1.3 "$T/07.mp4"
# 3. The phone syncs both (the take sped up), shows the files, plays offline.
side "$WEB/w09_queued.png" "-ss 1.5 -t 9 -i $PHONE/sync.mp4" "setpts=PTS*5.5/9" 5.5 "$T/app.txt" "$T/08.mp4"
side "$WEB/w09_queued.png" "-loop 1 -t 1.5 -i $PHONE/files.png" "null" 1.5 "$T/app.txt" "$T/09.mp4"
side "$WEB/w09_queued.png" "-ss 1.0 -t 3.5 -i $PHONE/play.mp4" "null" 3.5 "$T/player.txt" "$T/10.mp4"
# 4. The status bar's right end, airplane icon included, large on the left.
ffmpeg -v error -y -i "$PHONE/play-last.png" -vf "crop=300:110:780:8,scale=600:-1:flags=lanczos" "$T/zoom.png"
side "$T/zoom.png" "-loop 1 -t 1.8 -i $PHONE/play-last.png" "null" 1.8 "$T/player.txt" "$T/11.mp4" null

(cd "$T" && ls [01]*.mp4 | sed "s/^/file '/;s/$/'/") > "$T/list.txt"
ffmpeg -v error -y -f concat -safe 0 -i "$T/list.txt" -c copy "$T/all.mp4"
ffmpeg -v error -y -i "$T/all.mp4" -an -c:v libwebp_anim -loop 0 -lossless 0 -q:v 72 -compression_level 6 "$OUT"
