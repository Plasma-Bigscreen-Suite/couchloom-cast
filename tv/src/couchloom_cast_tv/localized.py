"""KDE's i18n functions for QML (i18n, i18nc, i18np, i18nd, i18ndc, i18ndp).

A C++ KDE application gets them from KLocalization::setupLocalizedContext. This is the same
thing for a Python host: a context object whose methods every QML file can call, including the
library's own (its QuitDialog and ComboBoxDelegate use i18nd). Catalogs are read with gettext
from the system locale directory ('couchloom-cast' for this app, 'bigscreen-ui' for the library).
"""

from __future__ import annotations

import gettext

from PySide6.QtCore import QObject, Slot

APP_DOMAIN = "couchloom-cast"


def _subst(text: str, args) -> str:
    for i, value in enumerate(args, start=1):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        text = text.replace(f"%{i}", str(value))
    return text


class Localized(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._catalogs: dict[str, gettext.NullTranslations] = {}

    def _t(self, domain: str) -> gettext.NullTranslations:
        if domain not in self._catalogs:
            self._catalogs[domain] = gettext.translation(domain, fallback=True)
        return self._catalogs[domain]

    def _ctx(self, domain: str, context: str, text: str) -> str:
        return self._t(domain).pgettext(context, text)

    def _plural(self, domain: str, singular: str, plural: str, count) -> str:
        return self._t(domain).ngettext(singular, plural, int(count))

    @Slot(str, result=str)
    @Slot(str, "QVariant", result=str)
    @Slot(str, "QVariant", "QVariant", result=str)
    @Slot(str, "QVariant", "QVariant", "QVariant", result=str)
    @Slot(str, "QVariant", "QVariant", "QVariant", "QVariant", result=str)
    @Slot(str, "QVariant", "QVariant", "QVariant", "QVariant", "QVariant", result=str)
    def i18n(self, text, *args):
        return _subst(self._t(APP_DOMAIN).gettext(text), args)

    @Slot(str, str, result=str)
    @Slot(str, str, "QVariant", result=str)
    @Slot(str, str, "QVariant", "QVariant", result=str)
    def i18nc(self, context, text, *args):
        return _subst(self._ctx(APP_DOMAIN, context, text), args)

    @Slot(str, str, "QVariant", result=str)
    @Slot(str, str, "QVariant", "QVariant", result=str)
    def i18np(self, singular, plural, count, *args):
        return _subst(self._plural(APP_DOMAIN, singular, plural, count), (count, *args))

    @Slot(str, str, result=str)
    @Slot(str, str, "QVariant", result=str)
    @Slot(str, str, "QVariant", "QVariant", result=str)
    def i18nd(self, domain, text, *args):
        return _subst(self._t(domain).gettext(text), args)

    @Slot(str, str, str, result=str)
    @Slot(str, str, str, "QVariant", result=str)
    def i18ndc(self, domain, context, text, *args):
        return _subst(self._ctx(domain, context, text), args)

    @Slot(str, str, str, "QVariant", result=str)
    @Slot(str, str, str, "QVariant", "QVariant", result=str)
    def i18ndp(self, domain, singular, plural, count, *args):
        return _subst(self._plural(domain, singular, plural, count), (count, *args))
