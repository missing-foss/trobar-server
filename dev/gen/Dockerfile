# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later

# One-shot seeder: generates the fake test library into the /music volume, then
# exits. python:3.12-slim + ffmpeg, and DejaVu for the titles on the showcase
# library's covers. The manifest is mounted at /testlib.json.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg flac fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY generate.py /generate.py
CMD ["python3", "/generate.py"]
