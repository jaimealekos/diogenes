"""Modo noche o día: se aplica al arrancar, al guardar Preferencias y cuando Windows cambia el suyo."""
from __future__ import annotations

import re

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel

from . import skin as S

ICON_PROPERTY = "skinIcon"     # [nombre, papel en reposo, papel activo]
ICON_SIZE = 16
ICON_GAP = 4    # aire que se suma al que Qt deja entre icono y texto: 8 px, los del manual
# Papeles que se escriben dentro del HTML de los rótulos; en cada modo son colores distintos entre sí.
HTML_ROLES = ("text", "text-secondary", "text-tertiary", "accent-text", "error-text", "warning-text",
              "success-text", "info-text", "text-selection")
SCHEMES = {"night": Qt.ColorScheme.Dark, "day": Qt.ColorScheme.Light, "system": Qt.ColorScheme.Unknown}


def set_icon(button: QAbstractButton, name: str, role: str = "text-secondary", active_role: str = "text") -> None:
    """Pone un icono que se vuelve a colorear al cambiar de modo."""
    button.setProperty(ICON_PROPERTY, [name, role, active_role])
    _paint_icon(button, S.current())


def _paint_icon(button: QAbstractButton, sk: S.Skin) -> None:
    gap = ICON_GAP if button.text() else 0
    button.setIconSize(QSize(ICON_SIZE + gap, ICON_SIZE))
    button.setIcon(sk.icon(*button.property(ICON_PROPERTY), ICON_SIZE, gap))


def recolor_html(text: str, old: S.Skin, new: S.Skin) -> str:
    """Cambia en un HTML los colores del modo anterior por los del nuevo."""
    table = {old.hex(r): new.hex(r) for r in HTML_ROLES}
    return re.sub("|".join(table), lambda m: table[m[0]], text)


class Appearance(QObject):
    """Aspecto activo de la aplicación. `changed` avisa a quien guarda colores en sus elementos."""
    changed = Signal()

    def __init__(self, app: QApplication, preference: str):
        super().__init__(app)
        self.app = app
        self.preference = preference
        app.styleHints().setColorScheme(SCHEMES[preference])
        self._apply(S.load(S.resolve_mode(preference)))
        app.styleHints().colorSchemeChanged.connect(lambda *_: self._refresh())

    def set_preference(self, preference: str) -> None:
        self.preference = preference
        # Fijarlo también en Qt lleva el modo a la barra de título y a los diálogos del sistema.
        self.app.styleHints().setColorScheme(SCHEMES[preference])
        self._refresh()

    def _refresh(self) -> None:
        old, mode = S.current(), S.resolve_mode(self.preference)
        if mode == old.mode:
            return
        new = S.load(mode)
        self._apply(new)
        for w in self.app.allWidgets():
            if isinstance(w, QLabel) and "#" in w.text():
                w.setText(recolor_html(w.text(), old, new))
            elif isinstance(w, QAbstractButton) and w.property(ICON_PROPERTY):
                _paint_icon(w, new)
            w.update()
        self.changed.emit()

    def _apply(self, sk: S.Skin) -> None:
        self.app.setFont(sk.font())
        self.app.setStyleSheet(sk.stylesheet())
