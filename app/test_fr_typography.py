# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""French puts a space before a colon, and that space must not break: with
an ordinary one, a narrow card can wrap the colon onto a line of its own;
with none, it reads as English."""

import os
import re
import unittest

from babel.messages.pofile import read_po

CATALOG = os.path.join(os.path.dirname(__file__), "translations", "fr", "LC_MESSAGES", "messages.po")


def _strings(message) -> list[str]:
    s = message.string
    return [x for x in (s if isinstance(s, tuple) else (s,)) if x]


class FrenchColonTest(unittest.TestCase):
    def test_every_colon_after_a_space_has_a_non_breaking_one(self):
        with open(CATALOG, "rb") as f:
            fr = read_po(f, locale="fr")
        checked = 0
        bad = []
        for m in fr:
            if not m.id:
                continue  # the header
            for s in _strings(m):
                checked += s.count(" :")
                # Punctuation only: a colon followed by a space or the end.
                # One that starts a token (`::`, `:ro`) isn't punctuation.
                bad += [s[max(0, x.start() - 20):x.end() + 10] for x in re.finditer(r"(?:^|[^\u00a0]):(?=\s|$)", s)]
        self.assertEqual([], bad, "a colon without a non-breaking space (U+00A0) before it")
        self.assertGreater(checked, 100, "the catalog should have its colons to check")


if __name__ == "__main__":
    unittest.main()
