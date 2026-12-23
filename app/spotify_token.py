#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-user Spotify refresh tokens, encrypted at rest with credential_store.

A refresh token reads its owner's private and collaborative Spotify playlists
for as long as the link lasts, so it is kept like the credentials that send
plays: AES-256-GCM, with the key in its own file, and bound to its person. It
stays in users.spotify_refresh_token, so "IS NOT NULL" still means linked.

The rules (cleartext converted at start, an unusable key, a lost key) are
sealed_token's, shared with the other providers.
"""

import logging

from sealed_token import SealedRefreshToken

_log = logging.getLogger(__name__)

FIELD = "spotify_refresh_token"

_tokens = SealedRefreshToken(FIELD, "Spotify", _log)

seal = _tokens.seal
seal_for_rotation = _tokens.seal_for_rotation
unseal = _tokens.unseal
convert_cleartext = _tokens.convert_cleartext
