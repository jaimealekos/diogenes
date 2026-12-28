"""Interfaz de las copias de seguridad: asignar un disco de copia y su sección en la ficha.

Las funciones puras (`backup_candidates`, `backup_actions`, `backup_line`) no tocan Qt y se
prueban sin ventana; los diálogos usan el estado y los trabajos ya existentes.
"""
from __future__ import annotations

import os
import uuid as uuidlib
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QListWidget, QListWidgetItem,
                               QMessageBox, QRadioButton, QStackedWidget, QVBoxLayout, QWidget)

from ..core import drives, model_access
from ..core.backup_status import disk_backup_status
from ..core.mirror import SPACE_MARGIN, first_level_match
from ..core.util import fmt_date, fmt_int, fmt_missing, fmt_size
from . import skin as S
from .common import button, head, html_escape, label

MIN_CAPACITY = 0.99     # capacidad de B ≥ 99 % de la de A

# Nombres que no cuentan como «contenido» de la raíz de un disco de copia.
_IGNORED_ROOT = {"system volume information", "$recycle.bin", ".diogenes_id", ".diogenes_backup"}

_STATE_TEXT = {"": "sin comprobar", "ok": "al día", "pending": "pendiente", "error": "error"}


def _get(row, key: str, default=None):
    try:
        value = row[key]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


@dataclass(frozen=True)
class Candidate:
    vol: object          # drives.Volume
    ok: bool
    reason: str          # "" si ok; si no, por qué no vale («demasiado pequeño: 1,8 TB < 2,0 TB»)
    clone: bool          # su .diogenes_id dice ser el disco A (copia clonada)


def backup_candidates(volumes, disk, unknown, a_letter: str | None) -> list[Candidate]:
    """Discos que pueden ser la copia de A: los desconocidos y los que dicen ser A (clones)."""
    a_uuid = _get(disk, "uuid", "") or ""
    a_total = _get(disk, "total_bytes", 0) or 0
    a_free = _get(disk, "free_bytes", 0) or 0
    a_name = _get(disk, "name", "A")
    used = max(0, a_total - a_free)
    clones = [v for v in volumes if a_uuid and v.uuid == a_uuid]
    include_a_volume = len(clones) >= 2     # dos copias del mismo uuid: elige el usuario
    picked: list = list(unknown)
    for v in clones:
        if v.letter != a_letter or include_a_volume:
            picked.append(v)

    out: list[Candidate] = []
    seen: set[int] = set()
    for v in picked:
        if id(v) in seen:
            continue
        seen.add(id(v))
        clone = bool(a_uuid and v.uuid == a_uuid)
        reason = ""
        if v.total < MIN_CAPACITY * a_total:
            reason = f"demasiado pequeño: {fmt_size(v.total)} < {fmt_size(a_total)}"
        elif used > v.total - SPACE_MARGIN:
            reason = (f"no cabe lo de «{a_name}»: ocupa {fmt_size(used)} y en el disco de copia "
                      f"quedan {fmt_size(v.total - SPACE_MARGIN)}")
        out.append(Candidate(v, not reason, reason, clone))
    out.sort(key=lambda c: (not c.ok, c.vol.letter))
    return out


def backup_actions(backup, a_on: bool, b_on: bool) -> dict[str, bool]:
    """Qué botones de una copia están activos según qué discos estén conectados y su estado."""
    both = a_on and b_on
    return {
        "check": both,
        "copy": both,
        "verify": both,
        "empty_trash": b_on and (_get(backup, "trash_bytes", 0) or 0) > 0,
        "promote": (b_on and not a_on and (_get(backup, "mirror_dir", "") or "") == ""
                    and _get(backup, "state", "") == "ok"),
        "remove": True,
    }


def backup_line(backup, b_letter: str | None, status_glyph: str) -> str:
    """Una copia en la ficha: glifo, etiqueta, estado, fechas y lo que falta por copiar."""
    label_text = html_escape(_get(backup, "label", "") or "disco de copia")
    letter_text = b_letter if b_letter else "desconectada"
    parts = [f"{status_glyph} {label_text} ({letter_text})",
             _STATE_TEXT.get(_get(backup, "state", "") or "", "sin comprobar")]
    last_check = _get(backup, "last_check", "")
    if last_check:
        parts.append(f"comprobada {fmt_date(last_check)}")
    last_sync = _get(backup, "last_sync", "")
    if last_sync:
        parts.append(f"última copia completa {fmt_date(last_sync)}")
    if (_get(backup, "state", "") or "") == "pending":
        parts.append(fmt_missing(_get(backup, 'missing_files', 0), _get(backup, 'missing_bytes', 0)))
    extra = _get(backup, "extra_files", 0) or 0
    if extra:
        parts.append(f"{fmt_int(extra)} sobrantes se apartarán")
    trash = _get(backup, "trash_bytes", 0) or 0
    if trash:
        parts.append(f"retirados: {fmt_size(trash)}")
    message = _get(backup, "message", "") or ""
    if message:
        parts.append(html_escape(message))
    return " · ".join(parts)


def backups_by_disk(lib) -> dict[int, list]:
    """Todas las copias agrupadas por el id del disco A (una sola lectura de la tabla)."""
    grouped: dict[int, list] = {}
    for b in lib.backups():
        grouped.setdefault(b["disk_id"], []).append(b)
    return grouped


# --------------------------------------------------------------------------- utilidades Qt
def _frame(d: QDialog, title: str, w: int = 640, h: int = 520):
    d.setWindowTitle(title)
    d.resize(w, h)


def _clear(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()


def _root_entries(root: str) -> list[str]:
    """Nombres del primer nivel de la raíz, sin los ficheros y carpetas propios del programa.

    Si la raíz no se puede leer, el error sube: no se puede confundir con un disco vacío.
    """
    with os.scandir(root) as it:
        return [e.name for e in it if e.name.casefold() not in _IGNORED_ROOT]


def _root_folders(root: str) -> list[str]:
    try:
        with os.scandir(root) as it:
            return [e.name for e in it if e.is_dir(follow_symlinks=False)
                    and e.name.casefold() not in _IGNORED_ROOT]
    except OSError:
        return []


def _reread_volume(vol):
    """Vuelve a leer el volumen elegido; None si ya no está o no es el mismo."""
    try:
        volumes = drives.list_volumes(with_bus=False)
    except OSError:
        return None
    for cur in volumes:
        if cur.letter != vol.letter:
            continue
        if (getattr(cur, "serial", None) == getattr(vol, "serial", None)
                and getattr(cur, "uuid", None) == getattr(vol, "uuid", None)
                and getattr(cur, "total", None) == getattr(vol, "total", None)):
            return cur
        return None
    return None


class AssignBackupDialog(QDialog):
    """Asignar a un disco un disco de copia, o adoptar uno que ya tiene contenido."""

    def __init__(self, state, jobs, disk_id, parent=None):
        super().__init__(parent)
        self.state = state
        self.jobs = jobs
        self.lib = state.lib
        self.disk_id = disk_id
        self.disk = self.lib.disk(disk_id)
        self.result_bid: int | None = None
        self._candidate: Candidate | None = None
        self._a_letter: str | None = None
        self._clone_resolved = False
        _frame(self, "Disco de copia", 680, 540)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(24, 20, 24, 20)
        name = self.disk["name"] if self.disk is not None else "A"
        self.lay.addWidget(head(f"Disco de copia de «{name}»"))
        self.intro = label(
            f"Conecta por USB el disco de copia. Debe tener al menos la capacidad de «{name}» "
            f"({fmt_size(self.disk['total_bytes'] if self.disk is not None else 0)}).", "Dim", wrap=True)
        self.lay.addWidget(self.intro)
        self.stack = QStackedWidget()
        self.lay.addWidget(self.stack, 1)

        page1 = QWidget()
        p1 = QVBoxLayout(page1)
        p1.setContentsMargins(0, 6, 0, 0)
        self.list = QListWidget()
        self.list.setSpacing(4)
        self.list.currentRowChanged.connect(self._update_next)
        p1.addWidget(self.list, 1)
        self.empty = label("No hay ningún disco USB libre. Conecta el disco de copia y espera unos segundos.",
                           "Dim", wrap=True)
        p1.addWidget(self.empty)
        self.stack.addWidget(page1)

        self.page2 = QWidget()
        self.page2_lay = QVBoxLayout(self.page2)
        self.page2_lay.setContentsMargins(0, 6, 0, 0)
        self.stack.addWidget(self.page2)

        bl = QHBoxLayout()
        bl.addStretch(1)
        self.cancel = button("Cancelar", cb=self.reject)
        self.back = button("Atrás", cb=self._back)
        self.next = button("Siguiente", obj="Primary", cb=self._next)
        self.assign = button("Asignar", obj="Primary", cb=self._assign_page2)
        for b in (self.cancel, self.back, self.next, self.assign):
            bl.addWidget(b)
        self.lay.addLayout(bl)

        self.state.connected_changed.connect(self._refresh)
        self._refresh()
        self._show_page(1)

    def done(self, r):
        try:
            self.state.connected_changed.disconnect(self._refresh)
        except (RuntimeError, TypeError):
            pass
        super().done(r)

    # ------------------------------------------------------------------
    def _refresh(self):
        if self.stack.currentIndex() != 0:
            return
        self.list.clear()
        cands = backup_candidates(self.state.volumes, self.disk, self.state.unknown_volumes(),
                                  self._a_letter_now())
        sk = S.current()
        for c in cands:
            v = c.vol
            used = max(0, (v.total or 0) - (v.free or 0))
            model = f" · {v.model}" if v.model else ""
            text = f"{v.letter}  {v.label or '(sin etiqueta)'} · {fmt_size(v.total)} · {fmt_size(used)} ocupados{model}"
            if c.clone:
                text += f" · dice ser «{self.disk['name']}» (copia clonada)"
            if not c.ok:
                text += f" · {c.reason}"
            it = QListWidgetItem(text)
            it.setData(Qt.ItemDataRole.UserRole, c)
            if not c.ok:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                it.setForeground(sk.c("text-secondary"))
            self.list.addItem(it)
        self.empty.setVisible(not cands)
        if cands:
            self.list.setCurrentRow(0)
        self._update_next()

    def _update_next(self, _row=None):
        it = self.list.currentItem()
        c = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        self.next.setEnabled(bool(c and c.ok))

    def _show_page(self, n: int):
        self.stack.setCurrentIndex(n - 1)
        self.back.setVisible(n == 2)
        self.next.setVisible(n == 1)
        self.assign.setVisible(n == 2)

    def _back(self):
        self._show_page(1)
        self._refresh()

    def _next(self):
        it = self.list.currentItem()
        if it is None:
            return
        c = it.data(Qt.ItemDataRole.UserRole)
        if c is None or not c.ok:
            return
        self._candidate = c
        if not self._resolve_clone_original():
            return
        try:
            entries = _root_entries(c.vol.root)
        except OSError:
            QMessageBox.warning(self, "Disco de copia", f"No se pudo leer {c.vol.letter}\\.")
            return
        if not entries:
            self._assign("")
            return
        self._build_page2(c)
        self._show_page(2)

    def _build_page2(self, cand: Candidate):
        _clear(self.page2_lay)
        self.page2_lay.addWidget(head("Este disco ya tiene contenido"))
        a_letter = self._a_letter_now()
        matches = []
        if a_letter:
            try:
                matches = first_level_match(a_letter + "\\", cand.vol.root)
            except OSError:
                matches = []
        name = self.disk["name"]
        radios: list[QRadioButton] = []
        if matches:
            for rel, matched, total in matches:
                folder = rel.rstrip("\\")
                where = ("la raíz del disco" if not rel else f"«{folder}»")
                rb = QRadioButton(f"La copia está en {where} — {matched} de {total} nombres coinciden")
                rb.setProperty("mirror_dir", rel)
                radios.append(rb)
                self.page2_lay.addWidget(rb)
        else:
            if a_letter is None:
                note = f"Conecta también «{name}» para reconocer la copia."
            else:
                note = f"No se pudo comparar con «{name}»; elige dónde está la copia."
            self.page2_lay.addWidget(label(note, "Dim", wrap=True))
            rb = QRadioButton("La copia está en la raíz del disco")
            rb.setProperty("mirror_dir", "")
            radios.append(rb)
            self.page2_lay.addWidget(rb)
            for folder in sorted(_root_folders(cand.vol.root), key=str.casefold):
                rb = QRadioButton(f"La copia está en «{folder}»")
                rb.setProperty("mirror_dir", folder + "\\")
                radios.append(rb)
                self.page2_lay.addWidget(rb)
        last = QRadioButton(f"No es una copia de «{name}»: al completar la copia, su contenido se apartará "
                            f"a .diogenes_backup\\retirados")
        last.setProperty("mirror_dir", "")
        self.page2_lay.addWidget(last)
        self.page2_lay.addWidget(label(
            "Nada se borra: lo que sobre o haya cambiado se mueve a .diogenes_backup\\retirados y puedes "
            "vaciarlo después desde la ficha.", "Dim", wrap=True))
        if matches and matches[0][2] and matches[0][1] >= 0.5 * matches[0][2]:
            radios[0].setChecked(True)
        else:
            last.setChecked(True)

    def _selected_mirror(self) -> str:
        for i in range(self.page2_lay.count()):
            w = self.page2_lay.itemAt(i).widget()
            if isinstance(w, QRadioButton) and w.isChecked():
                return w.property("mirror_dir") or ""
        return ""

    def _assign_page2(self):
        self._assign(self._selected_mirror())

    def _a_letter_now(self) -> str | None:
        return self._a_letter if self._a_letter is not None else self.state.letter(self.disk_id)

    def _ask_original(self, clones):
        """Pregunta cuál de los clones es el disco original; nunca se supone."""
        box = QMessageBox(self)
        box.setWindowTitle("Disco original")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f"Hay {len(clones)} discos conectados con la identidad de «{self.disk['name']}». "
                    f"¿Cuál es el original?")
        buttons = {}
        for v in clones:
            label = f"{v.letter}  {getattr(v, 'label', '') or '(sin etiqueta)'}".strip()
            buttons[box.addButton(label, QMessageBox.ButtonRole.AcceptRole)] = v
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return buttons.get(box.clickedButton())

    def _resolve_clone_original(self) -> bool:
        a_uuid = self.disk["uuid"] or ""
        clones = [v for v in getattr(self.state, "volumes", []) if a_uuid and v.uuid == a_uuid]
        if len(clones) < 2 or self._clone_resolved:
            return True
        chosen = self._ask_original(clones)
        if chosen is None:
            return False
        self._a_letter = chosen.letter
        self._clone_resolved = True
        connected = getattr(self.state, "connected", None)
        if isinstance(connected, dict):
            connected[self.disk_id] = chosen
        return True

    def _assign(self, mirror_dir: str):
        if self._candidate is None or self.disk is None:
            return
        if not self._resolve_clone_original():
            return
        vol = self._candidate.vol
        if self._a_letter_now() == vol.letter:
            QMessageBox.warning(self, "Disco de copia",
                                f"Ese es el disco «{self.disk['name']}» que está en el catálogo; elige el otro.")
            return
        current = _reread_volume(vol)
        if current is None:
            QMessageBox.warning(self, "Disco de copia",
                                f"El disco en {vol.letter} ya no es el elegido. Comprueba que sigue conectado "
                                f"y vuelve a intentarlo.")
            return
        vol = current
        a_key = self.disk["uuid"] or str(self.disk_id)
        new_uuid = None
        if vol.uuid and vol.copy_of == a_key and self.lib.backup_by_uuid(vol.uuid) is None:
            new_uuid = vol.uuid
        new_uuid = new_uuid or uuidlib.uuid4().hex
        written = drives.write_id_file(vol.root, new_uuid, name=f"copia de {self.disk['name']}", copy_of=a_key)
        if written is None:
            QMessageBox.warning(self, "Disco de copia",
                                f"No se pudo escribir en {vol.letter}\\. Comprueba que no está protegido contra escritura.")
            return
        try:
            bid = self.lib.add_backup(self.disk_id, vol, new_uuid, mirror_dir)
        except ValueError as ex:
            QMessageBox.warning(self, "Disco de copia", str(ex))
            return
        self.result_bid = bid
        self.state.poll(force=True)
        if self._a_letter_now():
            self.jobs.add("mirror-check", self.disk_id, self.disk["name"], backup_id=bid)
        self.state.catalog_changed.emit()
        self.accept()


class BackupSection(QWidget):
    """Bloque «copia de seguridad» de la ficha del disco."""

    def __init__(self, state, jobs, disk_id, parent=None):
        super().__init__(parent)
        self.state = state
        self.jobs = jobs
        self.lib = state.lib
        self.disk_id = disk_id
        self._loading = False
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(8)
        self.lay.addWidget(head("Copia de seguridad"))
        self.closed = QCheckBox("Disco completado (ya no se le añadirá material)")
        self.closed.toggled.connect(self._closed_changed)
        self.lay.addWidget(self.closed)
        self.offsite = QCheckBox("Tiene una copia correcta y estable fuera de casa (marcada a mano)")
        self.offsite.setToolTip("Para discos cuya copia ya existe pero no se va a conectar aquí: "
                                "cuentan como copia al día y no se recuerdan.")
        self.offsite.toggled.connect(self._offsite_changed)
        self.lay.addWidget(self.offsite)
        self.body = QWidget()
        self.body_lay = QVBoxLayout(self.body)
        self.body_lay.setContentsMargins(0, 0, 0, 0)
        self.body_lay.setSpacing(6)
        self.lay.addWidget(self.body)
        self.lay.addWidget(button("Añadir disco de copia", "plus", cb=self._add), 0, Qt.AlignmentFlag.AlignLeft)
        self._links = [(state.connected_changed, self.refresh),
                       (jobs.finished, self._job_finished),
                       (state.catalog_changed, self.refresh)]
        for sig, slot in self._links:
            sig.connect(slot)
        self.refresh()

    def detach(self):
        for sig, slot in self._links:
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._links = []

    def _closed_changed(self, on: bool):
        if self._loading:
            return
        self.lib.set_closed(self.disk_id, on)
        self.state.catalog_changed.emit()

    def _offsite_changed(self, on: bool):
        if self._loading:
            return
        self.lib.set_backup_offsite(self.disk_id, on)
        self.state.catalog_changed.emit()

    def _job_finished(self, _job=None):
        self.refresh()

    def _add(self):
        if AssignBackupDialog(self.state, self.jobs, self.disk_id, self).exec():
            self.refresh()

    def refresh(self):
        d = self.lib.disk(self.disk_id)
        if d is None:
            return
        self._loading = True
        self.closed.setChecked(bool(d["closed"]))
        self.offsite.setChecked(bool(d["backup_offsite"]))
        self._loading = False
        _clear(self.body_lay)
        backups = self.lib.backups(self.disk_id)
        if not backups:
            text = "Sin copia conectable; la de fuera de casa cuenta como al día." if d["backup_offsite"] \
                else "Sin copia de seguridad."
            self.body_lay.addWidget(label(text, "Dim"))
            return
        now = datetime.now()
        for b in backups:
            self._add_backup(d, b, now)

    def _add_backup(self, d, b, now):
        sk = S.current()
        vol = self.state.backups_connected.get(b["id"])
        b_letter = vol.letter if vol is not None else None
        a_on = self.state.letter(self.disk_id) is not None
        b_on = vol is not None
        status = disk_backup_status(d, [b], now)
        line = backup_line(b, b_letter, status.glyph)
        color = {"none": sk.hex("text-secondary"), "ok": sk.hex("accent-text"), "stale": sk.hex("warning-text"),
                 "error": sk.hex("error-text")}.get(status.mark, sk.hex("text-secondary"))
        html = f'<span style="color:{color}">{line[1:].strip()}</span>'
        box = QWidget()
        box_lay = QVBoxLayout(box)
        box_lay.setContentsMargins(0, 0, 0, 0)
        box_lay.setSpacing(6)
        box_lay.addWidget(label(html, rich=True, wrap=True))
        actions = backup_actions(b, a_on, b_on)
        row = QHBoxLayout()
        row.setSpacing(4)
        for text, key in (("Comprobar", "check"), ("Completar copia", "copy"),
                          ("Verificar a fondo", "verify"), ("Vaciar retirados", "empty_trash"),
                          ("Usar como disco principal", "promote"), ("Quitar", "remove")):
            btn = button(text, obj="Flat", cb=lambda k=key, bb=b, vv=vol: self._action(k, bb, vv))
            btn.setEnabled(actions[key])
            if not actions[key]:
                btn.setToolTip(self._tip(key, a_on, b_on))
            row.addWidget(btn)
        row.addStretch(1)
        box_lay.addLayout(row)
        self.body_lay.addWidget(box)

    def _tip(self, key: str, a_on: bool, b_on: bool) -> str:
        name = self.lib.disk(self.disk_id)["name"]
        if key == "empty_trash":
            return "No hay ficheros retirados que vaciar."
        if key == "promote":
            if not b_on:
                return "Conecta esta copia."
            if a_on:
                return f"«{name}» está conectado: desconéctalo para usar la copia como disco principal."
            return "La copia debe estar completa y al día para usarla como disco principal."
        if not a_on and not b_on:
            return f"Conecta «{name}» y esta copia."
        if not a_on:
            return f"Conecta «{name}»."
        if not b_on:
            return "Conecta esta copia."
        return ""

    def _toast(self, text: str):
        win = self.window()
        if hasattr(win, "toast"):
            win.toast(text)

    def _action(self, key: str, b, vol):
        if key == "remove":
            self._remove(b)
            return
        if key == "promote":
            self._promote(b, vol)
            return
        name = self.lib.disk(self.disk_id)["name"]
        if key == "verify":
            r = QMessageBox.question(self, "Verificar a fondo",
                                     "Relee los dos discos enteros y compara su contenido. Puede tardar horas.",
                                     defaultButton=QMessageBox.StandardButton.No)
            if r != QMessageBox.StandardButton.Yes:
                return
        if key == "empty_trash":
            letter = vol.letter if vol is not None else "el disco de copia"
            warning = ("" if (b["state"] or "") == "ok" else
                       " La copia no está al día: lo que hay en retirados puede ser la única versión de esos ficheros.")
            r = QMessageBox.question(
                self, "Vaciar retirados",
                f"Se borrarán definitivamente {fmt_size(b['trash_bytes'])} de retirados en {letter}.{warning} "
                f"No se puede deshacer.", defaultButton=QMessageBox.StandardButton.No)
            if r != QMessageBox.StandardButton.Yes:
                return
        job = self.jobs.add(f"mirror-{key.replace('_', '-')}", self.disk_id, name, backup_id=b["id"])
        what = {"check": "Comprobar copia", "copy": "Completar copia", "verify": "Verificación",
                "empty-trash": "Vaciar retirados"}.get(f"mirror-{key.replace('_', '-')}", "Copia")
        self._toast(f"{what} en marcha." if job is not None and job.state == "activo" else f"{what} en cola.")

    def _remove(self, b):
        name = self.lib.disk(self.disk_id)["name"]
        r = QMessageBox.question(
            self, "Quitar disco de copia",
            f"El disco de copia no se toca: solo deja de estar asignado a «{name}».",
            defaultButton=QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        self.lib.remove_backup(b["id"])
        self.state.catalog_changed.emit()

    def _promote(self, b, vol):
        d = self.lib.disk(self.disk_id)
        if d is None or vol is None:
            return
        letter = vol.letter
        r = QMessageBox.question(
            self, "Usar como disco principal",
            f"«{d['name']}» no está y su copia en {letter} pasará a ser el disco del catálogo. "
            f"Si el disco «{d['name']}» antiguo aparece después, ya no se reconocerá como «{d['name']}».",
            defaultButton=QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        current = _reread_volume(vol)
        if current is None:
            QMessageBox.warning(self, "Usar como disco principal",
                                f"El disco en {letter} ya no es el elegido. Comprueba que sigue conectado "
                                f"y vuelve a intentarlo.")
            return
        vol = current
        new_uuid = uuidlib.uuid4().hex
        if drives.write_id_file(vol.root, new_uuid, name=d["name"]) is None:
            QMessageBox.warning(self, "Usar como disco principal",
                                f"No se pudo escribir en {letter}\\. Comprueba que no está protegido contra escritura.")
            return
        model_access.carry_rules(self.state.settings, d["uuid"], new_uuid)
        self.lib.promote_backup(b["id"], vol, new_uuid)
        self.state.poll(force=True)
        self.state.catalog_changed.emit()
