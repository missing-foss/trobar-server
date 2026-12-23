#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A provider's per-user refresh tokens, encrypted at rest with credential_store.

One column of `users` per provider holds the token, so "IS NOT NULL" still
means linked. tidal_token and spotify_token each bind one instance; the rules
below are the same for both.

A token stored before encryption, in cleartext, is converted at the next start
(convert_cleartext). Until it is, it still works as it is: a conversion that
can't happen, because the key file is unusable, never unlinks anyone. With
such a key, a new link is refused (seal raises), and a token the provider
rotates during a sync is stored unencrypted until a start converts it
(seal_for_rotation). A stored token that can't be decrypted, because the key
was lost or changed, reads as None; the sync then clears the link as it does
for a token the provider rejects, and the person's Profile asks them to
connect again. A key file that exists but can't be used is a fault to fix, not
a lost key: the tokens are kept, and the sync skips that provider for those
people until it is fixed.
"""

import logging
import sqlite3

import credential_store

_log = logging.getLogger(__name__)

# The columns this may read and write. The column name is put into SQL, so it
# is checked against this set rather than trusted.
_COLUMNS = frozenset({"tidal_refresh_token", "spotify_refresh_token"})


def _is_sealed(stored: str) -> bool:
    return stored.startswith(credential_store.VERSION_PREFIX)


class SealedRefreshToken:
    """The refresh tokens in `users.<field>`, for `provider` (used in log lines).
    Logs go to `log`, the binding module's own logger, so LOG_LEVEL and log
    lines name the provider's module."""

    def __init__(self, field: str, provider: str, log: logging.Logger):
        if field not in _COLUMNS:
            raise ValueError(f"not a refresh-token column: {field!r}")
        self.field = field
        self.provider = provider
        self._log = log

    def seal(self, token: str, user_id: int) -> str:
        """`token` as stored. credential_store.CredentialKeyError if the key
        file can't be used: a new link is refused rather than stored
        unencrypted, as the Last.fm link is, and the person connects again
        once the key works."""
        return credential_store.encrypt(token, user_id, self.field)

    def seal_for_rotation(self, token: str, user_id: int) -> str:
        """seal(), for a token the provider has just rotated during a sync. The
        provider has already replaced the old one, so refusing to store this
        one would unlink the person. If the key file can't be used it is
        stored as it is instead, logged (never the token), and
        convert_cleartext seals it at a later start."""
        try:
            return self.seal(token, user_id)
        except credential_store.CredentialKeyError as e:
            self._log.warning("A renewed %s refresh token is stored unencrypted until the credential key "
                              "can be used: %s", self.provider, e)
            return token

    def unseal(self, stored: str | None, user_id: int) -> str | None:
        """The token to send to the provider, or None if there is none or it
        can't be decrypted: no key file, or one that doesn't open it. A token
        not converted yet is returned as it is. A key file that exists and
        can't be used raises credential_store.CredentialKeyError: the token
        may be good once the key is fixed, so it must be kept, not cleared."""
        if not stored:
            return None
        if not _is_sealed(stored):
            return stored
        return credential_store.decrypt_strict(stored, user_id, self.field)

    def convert_cleartext(self, conn: sqlite3.Connection) -> int:
        """Encrypts every token still stored in cleartext; returns how many it
        converted. Runs at every start and does nothing once all are
        converted. If the key can't be used it converts none, logs why, and
        leaves every token as it was: nobody's link is lost, and the next
        start tries again. The caller commits."""
        col = self.field
        rows = conn.execute(
            f"SELECT id, {col} FROM users "
            f"WHERE {col} IS NOT NULL AND {col} != '' "
            f"AND substr({col}, 1, ?) != ?",
            (len(credential_store.VERSION_PREFIX), credential_store.VERSION_PREFIX),
        ).fetchall()
        converted = 0
        for row in rows:
            try:
                sealed = credential_store.encrypt(row[col], row["id"], col)
            except credential_store.CredentialKeyError as e:
                self._log.warning("%d %s refresh token(s) stay unencrypted until the credential key can be used: %s",
                                  len(rows) - converted, self.provider, e)
                return converted
            # Only if it is still the token read: a sync may have rotated it since.
            updated = conn.execute(f"UPDATE users SET {col} = ? WHERE id = ? AND {col} = ?",
                                   (sealed, row["id"], row[col])).rowcount
            converted += updated
        if converted:
            self._log.info("Encrypted %d %s refresh token(s) stored in cleartext", converted, self.provider)
        return converted
