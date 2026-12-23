# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""One English word can need two translations: "Off" on the auto-fit button
is an action (Désactiver), and in the Plays from my devices summary a state
(Désactivé). The summary's has a context of its own, so each gets its own.

The French catalog is compiled here, in memory: tests don't depend on the
compiled catalogs a build makes."""

import contextlib
import io
import os
import unittest
from unittest import mock

import flask_babel
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations
from flask_babel import gettext

from test_routes import _RouteTestBase  # noqa: F401  (also sets DATA_DIR)

import js_i18n
import main

_FR = os.path.join(os.path.dirname(__file__), "translations", "fr", "LC_MESSAGES", "messages.po")


def _french():
    with open(_FR, "rb") as f:
        catalog = read_po(f, locale="fr")
    buf = io.BytesIO()
    write_mo(buf, catalog)
    buf.seek(0)
    return Translations(buf)


def _find(tree, name):
    if isinstance(tree, dict):
        if name in tree:
            return tree[name]
        for v in tree.values():
            found = _find(v, name)
            if found is not None:
                return found
    return None


class OffInFrenchTest(unittest.TestCase):
    def test_the_summary_says_a_state_and_the_button_an_action(self):
        with main.app.test_request_context(headers={"Accept-Language": "fr"}), \
                mock.patch.object(flask_babel.Domain, "get_translations", return_value=_french()):
            self.assertEqual((_find(js_i18n.build(), "profSumPlaysOff"), gettext("Off")), ("Désactivé", "Désactiver"))

    def test_english_says_off_for_both(self):
        with main.app.test_request_context(headers={"Accept-Language": "en"}):
            self.assertEqual((_find(js_i18n.build(), "profSumPlaysOff"), gettext("Off")), ("Off", "Off"))


class ThanksTitleTest(unittest.TestCase):
    """The thank-you card's title is one message, so French says « Merci »
    whole; the translator marks the accented part in brackets."""

    def _title(self, lang):
        with contextlib.ExitStack() as stack:
            stack.enter_context(main.app.test_request_context(headers={"Accept-Language": lang}))
            if lang == "fr":
                stack.enter_context(mock.patch.object(flask_babel.Domain, "get_translations", return_value=_french()))
            return str(main.app.jinja_env.from_string('{{ accent(_("Thank [you]")) }}').render())

    def test_french_says_merci_in_one_word_all_accented(self):
        self.assertEqual(self._title("fr"), '<span class="text-accent">Merci</span>')

    def test_english_accents_you(self):
        self.assertEqual(self._title("en"), 'Thank <span class="text-accent">you</span>')

    def test_the_page_uses_the_one_message(self):
        with open(os.path.join(os.path.dirname(__file__), "templates", "index.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn('{{ accent(_("Thank [you]")) }}', page)
        self.assertNotIn('_("Thank")', page)

    def test_without_brackets_it_is_plain_and_escaped(self):
        self.assertEqual(str(main.accent("Merci")), "Merci")
        self.assertEqual(str(main.accent("<b>[x]")), '&lt;b&gt;<span class="text-accent">x</span>')
        self.assertEqual(str(main.accent("a [b")), "a [b")
        self.assertEqual(str(main.accent("a <b> [c")), "a &lt;b&gt; [c")
        self.assertEqual(str(main.accent("[<i>]")), '<span class="text-accent">&lt;i&gt;</span>')


if __name__ == "__main__":
    unittest.main()
