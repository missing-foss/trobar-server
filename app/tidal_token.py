#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-user Tidal refresh tokens, encrypted at rest with credential_store.

A refresh token can write to its owner's Tidal account (playlist sharing), so
it is kept like the credentials that send plays: AES-256-GCM, with the key in
its own file, and bound to its person. It stays in users.tidal_refresh_token,
so "IS NOT NULL" still means linked.

The rules (cleartext converted at start, an unusable key, a lost key) are
sealed_token's, shared with the other providers.
"""

import logging

from sealed_token import SealedRefreshToken

_log = logging.getLogger(__name__)

FIELD = "tidal_refresh_token"

_tokens = SealedRefreshToken(FIELD, "Tidal", _log)

seal = _tokens.seal
seal_for_rotation = _tokens.seal_for_rotation
unseal = _tokens.unseal
convert_cleartext = _tokens.convert_cleartext
