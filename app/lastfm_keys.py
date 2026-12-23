#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which Last.fm API key a read for a person uses, and whose it is.

A person's own key (Profile) comes first, then the server's default key
(Administration). Since 2026-12-01 Last.fm refuses a key whose owner has no
Pro subscription, so when the person's own key was refused and the server's
was not, the server's key is used instead and the person is told so on their
Profile: the switch is never silent."""

import logging
import sqlite3
from typing import NamedTuple

import db
import lastfm

_log = logging.getLogger(__name__)


class ReadKey(NamedTuple):
    key: str          # "" means none set: lastfm falls back to its env var
    whose: str        # "own" or "server"
    fell_back: bool   # the person's own key was refused, so the server's is used


def server_key(conn: sqlite3.Connection) -> str:
    """This server's own key: the admin's default, else the deployment's
    LASTFM_API_KEY environment variable, as the Last.fm readers fall back."""
    return db.get_config(conn, "lastfm_api_key_default") or lastfm.LASTFM_API_KEY or ""


def read_key(conn: sqlite3.Connection, own_key: str | None) -> ReadKey:
    own = own_key or ""
    server = server_key(conn)
    if own and lastfm.key_refused(own) and server and not lastfm.key_refused(server):
        return ReadKey(server, "server", True)
    if own:
        return ReadKey(own, "own", False)
    return ReadKey(server, "server", False)


def refused(choice: ReadKey) -> str | None:
    """"own" or "server" when the key `choice` names was refused, else None.
    A fallback key refused as well counts as "own": the person's own key was
    refused first, and it is the one they can change."""
    key = choice.key or lastfm.LASTFM_API_KEY
    if not lastfm.key_refused(key):
        return None
    return "own" if choice.fell_back else choice.whose
