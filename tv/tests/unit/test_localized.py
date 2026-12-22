"""KDE's i18n functions for QML, on gettext catalogs (the fall-back is the English text)."""

from __future__ import annotations

import gettext
from typing import ClassVar

import pytest

from couchloom_cast_tv.localized import APP_DOMAIN, Localized


class Catalog(gettext.NullTranslations):
    """A German catalog in memory, standing in for a compiled .mo file."""

    TEXTS: ClassVar[dict[str, str]] = {
        "Living Room TV": "Wohnzimmer-TV",
        "Play %1 on %2": "%1 auf %2 abspielen",
    }
    CONTEXT: ClassVar[dict[tuple[str, str], str]] = {("button", "Play"): "Abspielen"}

    def gettext(self, message):
        return self.TEXTS.get(message, message)

    def pgettext(self, context, message):
        return self.CONTEXT.get((context, message), message)

    def ngettext(self, msgid1, msgid2, n):
        return "%1 Telefon" if n == 1 else "%1 Telefone"


@pytest.fixture
def localized(monkeypatch):
    def translation(domain, fallback=False):
        assert fallback  # a missing catalog must never fail the app
        return Catalog() if domain == APP_DOMAIN else gettext.NullTranslations()

    monkeypatch.setattr(gettext, "translation", translation)
    return Localized()


def test_i18n_substitutes_numbered_arguments(localized):
    assert localized.i18n("Living Room TV") == "Wohnzimmer-TV"
    assert localized.i18n("Play %1 on %2", "Alpine Light", "Living Room TV") == (
        "Alpine Light auf Living Room TV abspielen"
    )
    # QML numbers arrive as floats: whole ones are shown without ".0"
    assert localized.i18n("%1 of %2", 3.0, 2.5) == "3 of 2.5"


def test_i18nc_uses_the_context(localized):
    assert localized.i18nc("button", "Play") == "Abspielen"
    assert localized.i18nc("menu", "Play") == "Play"
    assert localized.i18nc("title", "%1 queued", "Alpine Light") == "Alpine Light queued"


def test_i18np_picks_the_plural_and_counts_as_the_first_argument(localized):
    assert localized.i18np("%1 phone", "%1 phones", 1) == "1 Telefon"
    assert localized.i18np("%1 phone", "%1 phones", 4.0) == "4 Telefone"
    assert localized.i18np("%1 phone", "%1 phones", 2, "Alex") == "2 Telefone"


def test_the_library_domain_is_its_own_catalog(localized):
    assert localized.i18nd("bigscreen-ui", "Living Room TV") == "Living Room TV"
    assert localized.i18nd(APP_DOMAIN, "Living Room TV") == "Wohnzimmer-TV"
    assert localized.i18ndc("bigscreen-ui", "button", "Quit %1", "Couchloom Cast") == "Quit Couchloom Cast"
    assert localized.i18ndc(APP_DOMAIN, "button", "Play") == "Abspielen"
    assert localized.i18ndp("bigscreen-ui", "%1 item", "%1 items", 1) == "1 item"
    assert localized.i18ndp("bigscreen-ui", "%1 item", "%1 items", 3) == "3 items"


def test_catalogs_are_read_once_per_domain(monkeypatch):
    calls = []

    def translation(domain, fallback=False):
        calls.append(domain)
        return gettext.NullTranslations()

    monkeypatch.setattr(gettext, "translation", translation)
    localized = Localized()
    localized.i18n("a")
    localized.i18n("b")
    localized.i18nd("bigscreen-ui", "c")
    assert calls == [APP_DOMAIN, "bigscreen-ui"]
