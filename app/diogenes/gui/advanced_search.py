"""Búsqueda avanzada: ventana que compone una orden para la línea de órdenes."""
from __future__ import annotations

import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QLineEdit, QToolButton,
                               QVBoxLayout, QWidget)

from ..core.query import FLAG_HELP, compose, decompose
from . import skin as S
from .appearance import set_icon
from .common import button, head, label

# Opciones con operador y valor numérico.
NUMERIC_FLAGS = ("--res", "--dur", "--fps", "--est", "--tam")
OPERATORS = ("=", ">", ">=", "<", "<=", "entre")
TIPO_VALUES = ("video", "foto", "raw", "audio", "doc", "otro", "todo")

# Opciones cuyo valor se elige entre los que conoce la biblioteca.
KNOWN_FLAGS = {
    "--disco": "disks",
    "--col": "collections",
    "--tag": "tag_names",
    "--cesta": "baskets",
    "--cam": "cameras",
}

ORDERS = (
    ("fecha (más nuevo primero)", "fecha"),
    ("fecha (más antiguo primero)", "+fecha"),
    ("nombre", "nombre"),
    ("tamaño", "tam"),
    ("duración", "dur"),
    ("resolución", "res"),
    ("valoración", "est"),
    ("disco", "disco"),
    ("cámara", "cam"),
)

_NUM = re.compile(r"^(>=|<=|>|<|=)?\s*([^\s-]+)\s*(?:-\s*(\S+))?$")


def _example(flag: str) -> str:
    for f, ex, _ in FLAG_HELP:
        if f == flag:
            return ex
    return ""


def _split_numeric(value: str) -> tuple[str, str, str]:
    """'>30s' -> ('>', '30s', ''); '1m-10m' -> ('entre', '1m', '10m')."""
    v = (value or "").strip()
    m = _NUM.match(v)
    if not m:
        return "=", v, ""
    op, a, b = m.group(1) or "=", m.group(2), m.group(3)
    if b:
        return "entre", a, b
    return op, a, ""


class ConditionRow(QWidget):
    """Una condición: opción, control de valor y botón para quitarla."""

    changed = Signal()
    removed = Signal()

    def __init__(self, lib, flag: str | None = None, value: str = "", parent=None):
        super().__init__(parent)
        self.lib = lib
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.flag = QComboBox()
        for k, _ex, description in FLAG_HELP:
            if k != "--orden":
                self.flag.addItem(f"{description} ({k})", k)
        i = self.flag.findData(flag) if flag else 0
        if flag and i < 0:
            self.flag.addItem(flag, flag)
            i = self.flag.count() - 1
        self.flag.setCurrentIndex(max(0, i))
        lay.addWidget(self.flag, 2)
        self.holder = QWidget()
        self.holder_lay = QHBoxLayout(self.holder)
        self.holder_lay.setContentsMargins(0, 0, 0, 0)
        self.holder_lay.setSpacing(6)
        lay.addWidget(self.holder, 3)
        self.remove_btn = QToolButton()
        set_icon(self.remove_btn, "close")
        self.remove_btn.setToolTip("Quitar esta condición")
        self.remove_btn.clicked.connect(lambda: self.removed.emit())
        lay.addWidget(self.remove_btn)
        self.op = self.v1 = self.v2 = self.combo = self.line = None
        self.flag.currentIndexChanged.connect(self._flag_changed)
        self._build_value(value)

    def _touch(self, *_):
        self.changed.emit()

    def _flag_changed(self, _=None):
        self._build_value()
        self.changed.emit()

    def _build_value(self, value: str = ""):
        while self.holder_lay.count():
            w = self.holder_lay.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self.op = self.v1 = self.v2 = self.combo = self.line = None
        flag = self.flag.currentData()
        if flag in NUMERIC_FLAGS:
            self._build_numeric(flag, value)
        elif flag == "--tipo":
            self.combo = QComboBox()
            self.combo.addItems(TIPO_VALUES)
            if value and self.combo.findText(value) < 0:
                self.combo.addItem(value)
            self.combo.setCurrentIndex(max(0, self.combo.findText(value)))
            self.combo.currentTextChanged.connect(self._touch)
            self.holder_lay.addWidget(self.combo, 1)
        elif flag in KNOWN_FLAGS:
            self.combo = QComboBox()
            self.combo.setEditable(True)
            self.combo.addItems(self._known_values(flag))
            self.combo.setCurrentIndex(-1)
            self.combo.setEditText("")
            if value:
                i = self.combo.findText(value)
                if i >= 0:
                    self.combo.setCurrentIndex(i)
                else:
                    self.combo.setEditText(value)
            self.combo.currentTextChanged.connect(self._touch)
            self.holder_lay.addWidget(self.combo, 1)
        else:
            self.line = QLineEdit()
            self.line.setPlaceholderText(_example(flag))
            self.line.setText(value or "")
            self.line.textChanged.connect(self._touch)
            self.holder_lay.addWidget(self.line, 1)

    def _build_numeric(self, flag: str, value: str):
        self.op = QComboBox()
        for o in OPERATORS:
            self.op.addItem(o, o)
        self.v1 = QLineEdit()
        self.v1.setPlaceholderText(_example(flag))
        self.v2 = QLineEdit()
        self.v2.setPlaceholderText(_example(flag))
        op, a, b = _split_numeric(value)
        self.op.setCurrentIndex(max(0, self.op.findData(op)))
        self.v1.setText(a)
        self.v2.setText(b)
        self.v2.setVisible(self.op.currentData() == "entre")
        self.op.currentIndexChanged.connect(self._op_changed)
        self.v1.textChanged.connect(self._touch)
        self.v2.textChanged.connect(self._touch)
        self.holder_lay.addWidget(self.op)
        self.holder_lay.addWidget(self.v1, 1)
        self.holder_lay.addWidget(self.v2, 1)

    def _op_changed(self, _=None):
        self.v2.setVisible(self.op.currentData() == "entre")
        self.changed.emit()

    def _known_values(self, flag: str) -> list[str]:
        source = KNOWN_FLAGS[flag]
        if source == "tag_names":
            return list(self.lib.tag_names())
        if source == "cameras":
            return list(self.lib.facets().get("cameras", []))
        rows = getattr(self.lib, source)()
        return [r["name"] for r in rows]

    def value_text(self) -> str:
        flag = self.flag.currentData()
        if flag in NUMERIC_FLAGS:
            if self.op.currentData() == "entre":
                a, b = self.v1.text().strip(), self.v2.text().strip()
                return f"{a}-{b}" if a and b else ""
            v = self.v1.text().strip()
            if not v:
                return ""
            return v if self.op.currentData() == "=" else self.op.currentData() + v
        if flag == "--tipo" or flag in KNOWN_FLAGS:
            return self.combo.currentText().strip()
        return self.line.text().strip()


class AdvancedSearchDialog(QDialog):
    """Construye con controles la misma orden que se escribe en la línea de órdenes."""

    def __init__(self, lib, text: str = "", parent=None):
        super().__init__(parent)
        self.lib = lib
        self.setWindowTitle("Búsqueda avanzada")
        self.resize(640, 520)
        self.rows: list[ConditionRow] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)

        form = QFormLayout()
        form.setHorizontalSpacing(16)
        self.words = QLineEdit()
        self.words.setPlaceholderText('Palabras o "frase exacta"')
        self.exclude = QLineEdit()
        self.exclude.setPlaceholderText("Palabras separadas por espacios")
        form.addRow("Buscar en nombres y carpetas", self.words)
        form.addRow("Excluir palabras", self.exclude)
        lay.addLayout(form)

        lay.addWidget(head("Condiciones"))
        self.rows_box = QWidget()
        self.rows_lay = QVBoxLayout(self.rows_box)
        self.rows_lay.setContentsMargins(0, 0, 0, 0)
        self.rows_lay.setSpacing(6)
        lay.addWidget(self.rows_box)
        lay.addWidget(button("Añadir condición", "plus", cb=lambda: self._add_row()), 0, Qt.AlignmentFlag.AlignLeft)

        oform = QFormLayout()
        oform.setHorizontalSpacing(16)
        self.order = QComboBox()
        for name, data in ORDERS:
            self.order.addItem(name, data)
        oform.addRow("Ordenar por", self.order)
        lay.addLayout(oform)

        lay.addWidget(head("Orden resultante"))
        self.preview = label("", "Dim", wrap=True)
        self.preview.setFont(S.current().font())
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.preview)
        lay.addStretch(1)

        bl = QHBoxLayout()
        bl.addStretch(1)
        cancel = button("Cancelar", cb=self.reject)
        search = button("Buscar", obj="Primary", cb=self.accept)
        search.setDefault(True)
        bl.addWidget(cancel)
        bl.addWidget(search)
        lay.addLayout(bl)

        self.words.textChanged.connect(self._refresh)
        self.exclude.textChanged.connect(self._refresh)
        self.order.currentIndexChanged.connect(self._refresh)

        words, excluded, conditions, order = decompose(text)
        self.words.setText(words)
        self.exclude.setText(" ".join(excluded))
        for flag, value in conditions:
            self._add_row(flag, value)
        if not conditions and not text.strip():
            self._add_row()
        i = self.order.findData(order)
        if i < 0 and order:
            self.order.addItem(order, order)
            i = self.order.count() - 1
        self.order.setCurrentIndex(max(0, i))
        self._refresh()

    def _add_row(self, flag: str | None = None, value: str = ""):
        row = ConditionRow(self.lib, flag, value)
        row.changed.connect(self._refresh)
        row.removed.connect(lambda r=row: self._remove_row(r))
        self.rows_lay.addWidget(row)
        self.rows.append(row)
        self._refresh()

    def _remove_row(self, row: ConditionRow):
        self.rows.remove(row)
        self.rows_lay.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._refresh()

    def _refresh(self, *_):
        self.preview.setText(self.query_text())

    def query_text(self) -> str:
        excluded = [w.lstrip("-") for w in self.exclude.text().split()]
        excluded = [w for w in excluded if w]
        conditions = [(r.flag.currentData(), r.value_text()) for r in self.rows]
        return compose(self.words.text(), excluded, conditions, self.order.currentData())
