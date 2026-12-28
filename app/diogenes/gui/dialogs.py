"""Diálogos: añadir disco, ficha de disco, preferencias."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QSpinBox, QStackedWidget, QTabWidget, QVBoxLayout, QWidget)

from ..core import drives, excludes
from ..core.model_access import access_to_dict
from ..core.util import KIND_LABEL, fmt_date, fmt_dur, fmt_hours, fmt_int, fmt_size
from . import skin as S
from .backup_dialogs import BackupSection
from .common import button, head, html_escape, label
from .disk_tasks import PENDING_LABEL, disk_task_views
from .model_access_tab import ModelAccessTab

# Línea en blanco que separa los bloques de texto de la ficha del disco.
SHEET_GAP = 16                 # aire entre los bloques de la ficha del disco
SPIN_INDENT = 9                # Qt no aplica a los números el relleno lateral de las demás cajas
SHEET_P = '<p style="margin:0 0 4px 0">'


# Preferencias: tamaño, mínimo y aire que se deja hasta el borde de la pantalla, en píxeles.
SETTINGS_W = 820
SETTINGS_MAX_H = 860
SETTINGS_SCREEN_GAP = 48
SETTINGS_MIN = (760, 480)
APPEARANCES = (("system", "Como Windows"), ("night", "Noche"), ("day", "Día"))


def _frame_dialog(d: QDialog, title: str, w: int = 640, h: int = 480):
    d.setWindowTitle(title)
    d.resize(w, h)


class ExcludeEditor(QWidget):
    """Lista de nombres de subcarpeta o fichero que el escaneo no cataloga."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.list = QListWidget()
        self.list.setFixedHeight(76)
        self.list.setToolTip("Nombres de subcarpetas o ficheros que no se catalogan (sin distinguir mayúsculas)")
        lay.addWidget(self.list)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Nombre de carpeta o fichero…")
        self.edit.returnPressed.connect(self.add_name)
        row.addWidget(self.edit, 1)
        row.addWidget(button("Añadir", cb=self.add_name))
        row.addWidget(button("Quitar", cb=self._remove))
        lay.addLayout(row)

    def set_rules(self, raw):
        self.list.clear()
        if raw is None:
            raw = excludes.DEFAULT_JSON
        for r in excludes.parse_rules(raw):
            self._append(r["name"], r["enabled"])

    def set_default(self):
        self.list.clear()
        for r in excludes.DEFAULT_RULES:
            self._append(r["name"], r["enabled"])

    def _append(self, name, enabled=True):
        it = QListWidgetItem(name)
        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        it.setCheckState(Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked)
        self.list.addItem(it)
        return it

    def add_name(self):
        name = self.edit.text().strip()
        if not name:
            return
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.text().casefold() == name.casefold():
                it.setCheckState(Qt.CheckState.Checked)
                self.list.setCurrentItem(it)
                self.edit.clear()
                return
        it = self._append(name, True)
        self.list.setCurrentItem(it)
        self.edit.clear()

    def _remove(self):
        row = self.list.currentRow()
        if row >= 0:
            self.list.takeItem(row)

    def dump(self) -> str:
        rules = [{"name": self.list.item(i).text(),
                  "enabled": self.list.item(i).checkState() == Qt.CheckState.Checked}
                 for i in range(self.list.count())]
        return excludes.dump_rules(rules)


class AddDiskDialog(QDialog):
    """Paso 1: buscar discos (con farol). Paso 2: nombre, colección y opciones."""

    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.lib = state.lib
        _frame_dialog(self, "Añadir disco", 700, 560)
        self.result_data = None
        sk = S.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        self.steps = QLabel()
        self.steps.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.steps)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)

        # paso 1: farol
        p1 = QWidget()
        l1 = QVBoxLayout(p1)
        self.lantern = QLabel()
        self.lantern.setTextFormat(Qt.TextFormat.RichText)
        self.lantern.setAlignment(Qt.AlignmentFlag.AlignCenter)
        l1.addStretch(1)
        l1.addWidget(self.lantern)
        msg = label(sk.msg("searching_usb"), "Dim")
        msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        l1.addWidget(msg)
        l1.addStretch(1)
        self.stack.addWidget(p1)

        # paso 2: elegir y nombrar
        p2 = QWidget()
        l2 = QVBoxLayout(p2)
        l2.setContentsMargins(0, 6, 0, 0)
        l2.addWidget(head("Discos encontrados"))
        self.list = QListWidget()
        self.list.setSpacing(4)
        self.list.currentRowChanged.connect(self._picked)
        l2.addWidget(self.list, 1)
        self.show_internal = QCheckBox("Mostrar también discos internos")
        self.show_internal.toggled.connect(self._fill)
        rl = QHBoxLayout()
        rl.addWidget(self.show_internal)
        rl.addStretch(1)
        rl.addWidget(button("Buscar otra vez", "refresh", cb=self.start))
        l2.addLayout(rl)
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        self.name = QLineEdit()
        self.coll = QComboBox()
        self.coll.setEditable(False)
        self.whisper = QCheckBox("Transcribir el audio con Whisper al terminar (necesita el disco conectado)")
        self.visual = QCheckBox("Preparar búsqueda visual por contenido (usa las miniaturas)")
        self.whisper.setChecked(True)
        self.visual.setChecked(True)
        self.exclude = ExcludeEditor()
        self.exclude.set_default()
        form.addRow("Nombre", self.name)
        form.addRow("Colección", self.coll)
        form.addRow("Además", self.whisper)
        form.addRow("", self.visual)
        form.addRow("Omitir", self.exclude)
        l2.addLayout(form)
        self.est = QLabel()
        self.est.setObjectName("Dim")
        self.est.setWordWrap(True)
        l2.addWidget(self.est)
        self.stack.addWidget(p2)

        bl = QHBoxLayout()
        bl.addStretch(1)
        self.cancel = button("Cancelar", cb=self.reject)
        self.go = button("Indexar", obj="Primary", cb=self._accept)
        self.go.setEnabled(False)
        bl.addWidget(self.cancel)
        bl.addWidget(self.go)
        lay.addLayout(bl)
        self.vols = []
        self.k = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._anim)
        self.coll.activated.connect(self._coll_pick)
        self._fill_collections()
        self.start()

    def _set_step(self, n):
        sk = S.current()
        parts = []
        for i, t in enumerate(["1. Detectar", "2. Nombrar", "3. Indexar"], 1):
            c = sk.hex("accent-text") if i == n else (sk.hex("text-secondary") if i > n else sk.hex("text"))
            parts.append(f'<span style="color:{c}">{t}</span>')
        self.steps.setText("&nbsp;&nbsp;&nbsp;".join(parts))

    def _fill_collections(self):
        self.coll.clear()
        for c in self.lib.collections():
            self.coll.addItem(c["name"], c["id"])
        self.coll.addItem("Nueva colección…", -1)

    def _coll_pick(self, i):
        if self.coll.itemData(i) == -1:
            name, ok = QInputDialog.getText(self, "Nueva colección", "Nombre:")
            if ok and name.strip():
                cid = self.lib.add_collection(name)
                self.coll.blockSignals(True)
                self._fill_collections()
                self.coll.setCurrentIndex(self.coll.findData(cid))
                self.coll.blockSignals(False)
            else:
                self.coll.setCurrentIndex(0)

    def start(self):
        self._set_step(1)
        self.stack.setCurrentIndex(0)
        self.go.setEnabled(False)
        self.k = 0
        self.timer.start(140)

    def _anim(self):
        sk = S.current()
        self.lantern.setText(f'<span style="color:{sk.hex("text-secondary")}">Buscando discos conectados…</span>')
        self.k += 1
        if self.k == 10:
            self.vols = [v for v in drives.list_volumes() if not v.is_system]
        if self.k > 12:
            self.timer.stop()
            self._set_step(2)
            self.stack.setCurrentIndex(1)
            self._fill()

    def _fill(self):
        sk = S.current()
        self.list.clear()
        show_int = self.show_internal.isChecked()
        vols = sorted(self.vols, key=lambda v: (not v.external, v.letter))
        for v in vols:
            if not v.external and not show_int:
                continue
            known = self.lib.find_disk_for_volume(v)
            used = v.total - v.free
            status = (f'<span style="color:{sk.hex("warning-text")}">Ya catalogado como «{html_escape(known["name"])}»'
                      f' · se escanearán solo los cambios</span>' if known else
                      f'<span style="color:{sk.hex("accent-text")}">Nuevo: no está en el catálogo</span>')
            html = (f'<b>{v.letter}\\ {html_escape(v.label or "(sin etiqueta)")}</b>'
                    f'&nbsp;&nbsp;<span style="color:{sk.hex("text-secondary")}">{html_escape(v.model or v.bus or "")} · '
                    f'{fmt_size(v.total)} · {v.fs} · {fmt_size(used)} usados · {"externo" if v.external else "interno"}</span><br>'
                    f'{status}')
            it = QListWidgetItem()
            it.setData(Qt.ItemDataRole.UserRole, (v, known))
            lab = QLabel(html)
            lab.setTextFormat(Qt.TextFormat.RichText)
            lab.setContentsMargins(8, 6, 8, 6)
            it.setSizeHint(QSize(10, lab.fontMetrics().height() * 2 + 26))
            self.list.addItem(it)
            self.list.setItemWidget(it, lab)
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self.est.setText("No hay discos externos conectados. Conecta uno y pulsa «buscar otra vez». "
                             "(Si es un disco interno o de red, marca «mostrar también discos internos».)")

    def _picked(self, row):
        it = self.list.item(row)
        if not it:
            self.go.setEnabled(False)
            return
        v, known = it.data(Qt.ItemDataRole.UserRole)
        self.go.setEnabled(True)
        if known:
            self.name.setText(known["name"])
            self.name.setEnabled(False)
            i = self.coll.findData(known["collection_id"])
            self.coll.setCurrentIndex(max(0, i))
            self.coll.setEnabled(False)
            self.whisper.setChecked(bool(known["opt_whisper"]))
            self.visual.setChecked(bool(known["opt_visual"]))
            self.exclude.set_rules(known["opt_exclude"])
            self.go.setText("Volver a escanear")
            n = self.lib.con.execute("SELECT COUNT(*) FROM files WHERE disk_id=?", (known["id"],)).fetchone()[0]
            self.est.setText(f"Este disco ya está en el catálogo ({fmt_int(n)} ficheros). "
                             f"Solo se analizará lo nuevo o modificado.")
        else:
            self.name.setText(v.label or f"Disco {v.letter[0]}")
            self.name.setEnabled(True)
            self.coll.setEnabled(True)
            self.whisper.setChecked(True)
            self.visual.setChecked(True)
            self.exclude.set_default()
            self.go.setText("Indexar")
            used = v.total - v.free
            clips = used / 400e6
            self.est.setText(f"≈ {fmt_size(used)} de material. La estructura de carpetas tarda un par de minutos; "
                             f"las miniaturas y metadatos ≈ 1 s por clip (unos {fmt_dur(clips, True)} si son vídeos). "
                             f"Puedes navegar mientras tanto y pausar cuando quieras.")

    def _accept(self):
        it = self.list.currentItem()
        if not it:
            return
        v, known = it.data(Qt.ItemDataRole.UserRole)
        cid = self.coll.currentData()
        if cid in (None, -1):
            cid = self.lib.add_collection("Archivo")
        if not self.name.text().strip():
            return
        self.result_data = {"volume": v, "known": known, "name": self.name.text().strip(), "collection_id": cid,
                            "whisper": self.whisper.isChecked(), "visual": self.visual.isChecked(),
                            "exclude": self.exclude.dump()}
        self.accept()


class DiskSheet(QDialog):
    """Ficha completa de un disco."""

    def __init__(self, state, jobs, disk_id, parent=None):
        super().__init__(parent)
        self.state = state
        self.jobs = jobs
        self.lib = state.lib
        self.did = disk_id
        _frame_dialog(self, "Ficha del disco", 800, 640)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(24, 20, 24, 20)
        self.lay.setSpacing(12)
        self.body = QLabel()
        self.body.setTextFormat(Qt.TextFormat.RichText)
        self.body.setWordWrap(True)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(8)
        self.name = QLineEdit()
        self.coll = QComboBox()
        for c in self.lib.collections():
            self.coll.addItem(c["name"], c["id"])
        self.notes = QPlainTextEdit()
        self.notes.setFixedHeight(60)
        self.notes.setPlaceholderText("Dónde está guardado, estado, observaciones…")
        self.wh = QCheckBox("Transcribir con Whisper")
        self.vi = QCheckBox("Búsqueda visual")
        self.exclude = ExcludeEditor()
        form.addRow("Nombre", self.name)
        form.addRow("Colección", self.coll)
        form.addRow("Notas", self.notes)
        ol = QHBoxLayout()
        ol.setContentsMargins(0, 8, 0, 0)
        ol.setSpacing(24)
        ol.addWidget(self.wh)
        ol.addWidget(self.vi)
        ol.addStretch(1)
        form.addRow("Opciones", ol)
        form.addRow("Omitir", self.exclude)
        self.lay.addWidget(self.body)
        self.lay.addLayout(form)
        acts = QHBoxLayout()
        acts.setSpacing(8)
        self.b_rescan = button("Re-escanear cambios", "refresh", cb=lambda: self._act("scan"))
        self.b_thumbs = button("Completar miniaturas", "photo", cb=lambda: self._act("analyze"))
        self.b_whisper = button("Transcribir disco", "wave", cb=lambda: self._act("whisper"))
        self.b_visual = button("Búsqueda visual", "eye", cb=lambda: self._act("visual"))
        for b in (self.b_rescan, self.b_thumbs, self.b_whisper, self.b_visual):
            acts.addWidget(b)
        self.lay.addLayout(acts)
        self.backup_section = BackupSection(state, jobs, disk_id, self)
        self.lay.addSpacing(4)
        self.lay.addWidget(self.backup_section)
        self.lay.addSpacing(SHEET_GAP)
        acts2 = QHBoxLayout()
        acts2.setSpacing(8)
        acts2.addWidget(button("Imprimir (PDF)", "print", cb=self._print))
        acts2.addWidget(button("Explorar", "folder", cb=self._explore))
        acts2.addWidget(button("Quitar del catálogo", "trash", obj="Danger", cb=self._delete))
        acts2.addStretch(1)
        acts2.addWidget(button("Guardar y cerrar", "check", obj="Primary", cb=self._save))
        self.lay.addLayout(acts2)
        self.deleted = False
        self.load()
        self._dirty = False
        self._facts = None
        self._t = QTimer(self)
        self._t.timeout.connect(self._tick)
        self._t.start(700)
        # Repintado ligero con cada cambio de los trabajos; consultas pesadas solo cuando cambian de verdad.
        self._links = [(self.state.connected_changed, self._full_refresh), (self.jobs.changed, self._mark_dirty),
                       (self.jobs.finished, self._full_refresh)]
        for sig, slot in self._links:
            sig.connect(slot)
        self._full_refresh()
        # La etiqueta con ajuste de línea no cuenta en el alto mínimo: se calcula para el ancho real.
        self.resize(self.width(), max(self.height(), self.heightForWidth(self.width())))

    def load(self):
        d = self.lib.disk(self.did)
        self.d = d
        self.name.setText(d["name"])
        self.coll.setCurrentIndex(max(0, self.coll.findData(d["collection_id"])))
        self.notes.setPlainText(d["notes"] or "")
        self.wh.setChecked(bool(d["opt_whisper"]))
        self.vi.setChecked(bool(d["opt_visual"]))
        self.exclude.set_rules(d["opt_exclude"])
        self._notes_loaded = self.notes.toPlainText()

    def reject(self):
        if self.notes.toPlainText() != self._notes_loaded:
            r = QMessageBox.question(
                self, "Cerrar ficha",
                "Hay cambios en las notas sin guardar. ¿Cerrar sin guardar?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if r != QMessageBox.StandardButton.Yes:
                return
        super().reject()

    def _mark_dirty(self, _job=None):
        self._dirty = True

    def _tick(self):
        if self._dirty:
            self.refresh()

    def done(self, r):
        # El diálogo tiene padre y sigue vivo tras cerrarse: que no repinte un disco quizá ya borrado.
        self._t.stop()
        for sig, slot in self._links:
            sig.disconnect(slot)
        self.backup_section.detach()
        super().done(r)

    def _full_refresh(self, _arg=None):
        d = self.lib.disk(self.did)
        if d is None:
            return
        self.d = d   # tras un escaneo cambian fechas y espacio
        self._facts = (self.lib.disk_breakdown(self.did), self.lib.disk_live(self.did))
        self.refresh()

    def refresh(self):
        self._dirty = False
        sk = S.current()
        d = self.d
        on = self.state.letter(self.did)
        used = (d["total_bytes"] or 0) - (d["free_bytes"] or 0)
        frac = used / d["total_bytes"] if d["total_bytes"] else 0
        stale = ""
        try:
            days = (datetime.now() - datetime.strptime(d["last_seen"][:10], "%Y-%m-%d")).days
            if days > 730 and not on:
                stale = (f'<p style="margin:0 0 4px 0; color:{sk.hex("warning-text")}">Lleva {days // 365} años sin conectarse. '
                         f'Los discos duros parados conviene encenderlos de vez en cuando.</p>')
        except (TypeError, ValueError):   # sin fecha de última conexión
            pass
        bd, live = self._facts
        rows = "".join(
            f'<tr><td style="color:{sk.hex("text-secondary")}; padding-right:16px">{KIND_LABEL.get(r["kind"], r["kind"]).capitalize()}</td>'
            f'<td align="right" style="padding-right:16px">{fmt_int(r["c"])}</td>'
            f'<td align="right" style="padding-right:16px">{fmt_size(r["s"])}</td>'
            f'<td align="right" style="color:{sk.hex("text-secondary")}">{fmt_dur(r["d"], True) if r["d"] else ""}</td></tr>'
            for r in bd)
        pend = self.lib.disk_pending(self.did)
        views = disk_task_views(pend, bool(on), self.did, self.jobs.jobs)
        pend_txt = " · ".join(
            f'{fmt_int(views[k].pending)} {PENDING_LABEL[k]}' +
            (f' ({html_escape(views[k].status)})' if views[k].state in ("running", "paused", "queued", "error") else "")
            for k in ("analyze", "whisper", "visual"))
        state_txt = (f'<span style="color:{sk.hex("accent-text")}">Conectado en {on}</span>' if on else
                     f'<span style="color:{sk.hex("text-tertiary")}">Desconectado</span>')
        self.body.setText(
            f'<p style="margin:0 0 8px 0"><span style="font-size:{sk.px("font-size-4")}px; font-weight:700">'
            f'{html_escape(d["name"])}</span> &nbsp; {state_txt}</p>'
            f'<p style="margin:0 0 {SHEET_GAP}px 0; color:{sk.hex("text-secondary")}">Etiqueta {html_escape(d["label"] or "—")} · nº serie {d["serial"]} · '
            f'{d["fs"] or ""} · {html_escape(d["model"] or "")}</p>'
            f'{SHEET_P}Ocupado: {fmt_size(used)} de {fmt_size(d["total_bytes"])} ({int(frac * 100)} %)</p>'
            f'{SHEET_P}{fmt_int(live["files"])} ficheros · {fmt_size(live["size"])} · '
            f'<b>{fmt_hours(live["secs"])}</b> de material · rodado entre {fmt_date(live["date_min"])} y '
            f'{fmt_date(live["date_max"])}</p>'
            f'<p style="margin:0 0 {SHEET_GAP}px 0; color:{sk.hex("text-secondary")}">Cámaras: {html_escape(live["cameras"] or "—")}</p>'
            f'<table cellspacing="0" cellpadding="2" style="margin:{SHEET_GAP}px 0 {SHEET_GAP}px -2px">{rows}</table>'
            f'<p style="margin:{SHEET_GAP}px 0 4px 0; color:{sk.hex("text-secondary")}">Añadido {fmt_date(d["added"])} · '
            f'último escaneo {fmt_date(d["last_scan"], True)} · '
            f'visto por última vez {fmt_date(d["last_seen"], True)}</p>'
            f'<p style="margin:0 0 4px 0; color:{sk.hex("text-secondary")}">Pendiente: {pend_txt}</p>' + stale)
        for kind, b in (("scan", self.b_rescan), ("analyze", self.b_thumbs),
                        ("whisper", self.b_whisper), ("visual", self.b_visual)):
            v = views[kind]
            b.setEnabled(v.action is not None)
            b.setText(v.button_text[:1].upper() + v.button_text[1:])
            b.setToolTip(v.tooltip)

    def _act(self, kind):
        pending = self.lib.disk_pending(self.did)
        connected = bool(self.state.letter(self.did))
        v = disk_task_views(pending, connected, self.did, self.jobs.jobs)[kind]
        if v.action is None:
            return
        if v.action == "resume" and v.job is not None:
            self.jobs.resume(v.job)
            message = "Reanudando el trabajo."
        else:
            message = self._toast(kind, self.jobs.add(kind, self.did, self.d["name"]))
        self.refresh()
        if self.parent() is not None:
            self.parent().toast(message)

    def _toast(self, kind, job):
        # _act solo llega aquí si ningún trabajo cubría la tarea: el trabajo es nuevo.
        what = {"scan": "Re-escaneo", "analyze": "Miniaturas", "whisper": "Transcripción",
                "visual": "Búsqueda visual"}[kind]
        return f"{what} en marcha." if job is not None and job.state == "activo" else f"{what} en cola."

    def _save(self):
        self.lib.update_disk(self.did, name=self.name.text().strip() or self.d["name"],
                             collection_id=self.coll.currentData(), notes=self.notes.toPlainText(),
                             opt_whisper=int(self.wh.isChecked()), opt_visual=int(self.vi.isChecked()),
                             opt_exclude=self.exclude.dump())
        self.state.catalog_changed.emit()
        self.accept()

    def _explore(self):
        self._save()
        self.parent().explore_disk(self.did)

    def _print(self):
        self.parent().export_disk_sheet(self.did)

    def _delete(self):
        if self.jobs.has_disk(self.did):
            QMessageBox.information(self, "Disco ocupado",
                                    "Hay trabajos en marcha, en pausa o en cola de este disco o de sus copias. "
                                    "Páralos primero.")
            return
        r = QMessageBox.question(
            self, "Quitar disco",
            f"¿Quitar «{self.d['name']}» del catálogo?\n\nSe borrarán sus datos, miniaturas, transcripciones y "
            f"etiquetas del catálogo (no se toca nada del disco). No se puede deshacer.")
        if r == QMessageBox.StandardButton.Yes:
            self.lib.delete_disk(self.did)
            self.deleted = True
            self.state.catalog_changed.emit()
            self.accept()


class SettingsDialog(QDialog):
    def __init__(self, state, jobs, parent=None):
        super().__init__(parent)
        self.state = state
        height = min(SETTINGS_MAX_H, self.screen().availableGeometry().height() - SETTINGS_SCREEN_GAP)
        _frame_dialog(self, "Preferencias", SETTINGS_W, height)
        self.setMinimumSize(*SETTINGS_MIN)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 16)
        lay.setSpacing(12)
        self.tabs = QTabWidget()
        self.models = ModelAccessTab(state, jobs)
        self.tabs.addTab(self._general_page(), "General")
        self.tabs.addTab(self.models, "Modelos (MCP)")
        lay.addWidget(self.tabs, 1)
        self.error = label(obj="ErrorText", wrap=True)
        self.error.hide()
        lay.addWidget(self.error)
        foot = QHBoxLayout()
        self.summary = label(self.models.summary, "Note")
        self.models.summary_changed.connect(self.summary.setText)
        self.tabs.currentChanged.connect(lambda i: self.summary.setVisible(i == 1))
        self.summary.hide()
        foot.addWidget(self.summary)
        foot.addStretch(1)
        foot.addWidget(button("Cancelar", cb=self.reject))
        save = button("Guardar", "check", obj="Primary", cb=self._save)
        save.setDefault(True)
        foot.addWidget(save)
        lay.addLayout(foot)

    def _general_page(self) -> QWidget:
        st = self.state.settings
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 16, 0, 0)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(8)
        self.appearance = QComboBox()
        for mode, name in APPEARANCES:
            self.appearance.addItem(name, mode)
        self.appearance.setCurrentIndex(max(0, self.appearance.findData(st["appearance"])))
        form.addRow("Aspecto", self.appearance)
        self.threads = QSpinBox()
        self.threads.setRange(1, 8)
        self.threads.setValue(int(st["scan_threads"] or 3))
        form.addRow("Hilos de escaneo", self.threads)
        self.par = QSpinBox()
        self.par.setRange(1, 3)
        self.par.setValue(int(st["max_parallel"] or 1))
        self.par.setToolTip("1 = prudente: un trabajo pesado cada vez (recomendado)")
        form.addRow("Trabajos a la vez", self.par)
        bl = QHBoxLayout()
        bl.setSpacing(8)
        self.backup = QLineEdit(st["backup_dir"] or "")
        self.backup.setPlaceholderText("Carpeta extra para copias del catálogo (otro disco, nube…)")
        bl.addWidget(self.backup, 1)
        bl.addWidget(button("Elegir…", cb=self._pick))
        form.addRow("Copias del catálogo", bl)
        self.days = QSpinBox()
        self.days.setRange(0, 90)
        raw_days = st["auto_backup_days"]
        try:
            self.days.setValue(7 if raw_days is None or raw_days == "" else int(raw_days))
        except (TypeError, ValueError):
            self.days.setValue(7)
        self.days.setSuffix(" días (0 = nunca)")
        form.addRow("Copia automática cada", self.days)
        self.lang = QComboBox()
        for code, name in (("es", "Español"), ("auto", "Detectar"), ("en", "Inglés"), ("ca", "Catalán"),
                           ("fr", "Francés"), ("ar", "Árabe"), ("tr", "Turco"), ("uk", "Ucraniano")):
            self.lang.addItem(name, code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(st["whisper_lang"])))
        form.addRow("Idioma de las entrevistas", self.lang)
        self.gpu = QCheckBox("Usar la tarjeta gráfica (NVIDIA) para Whisper (desactívalo si el equipo se cuelga)")
        self.gpu.setChecked(bool(st["use_gpu"]))
        form.addRow("", self.gpu)
        self.auto_mirror = QCheckBox("Completar las copias de seguridad sin preguntar")
        self.auto_mirror.setChecked(bool(st["auto_mirror"]))
        form.addRow("", self.auto_mirror)
        for spin in (self.threads, self.par, self.days):
            spin.findChild(QLineEdit).setTextMargins(SPIN_INDENT, 0, 0, 0)
        lay.addLayout(form)
        lay.addStretch(1)
        b = QHBoxLayout()
        b.addWidget(button("Hacer copia ahora", "backup", cb=self._backup_now))
        b.addStretch(1)
        lay.addLayout(b)
        return page

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta para copias del catálogo", self.backup.text())
        if d:
            self.backup.setText(d)

    def _backup_now(self):
        """Guarda solo «General»: los permisos de los modelos esperan a «Guardar»."""
        if self._write(self._general_values()):
            self.parent().backup_now()

    def _general_values(self) -> dict:
        return {"appearance": self.appearance.currentData(),
                "scan_threads": self.threads.value(), "backup_dir": self.backup.text().strip(),
                "auto_backup_days": self.days.value(), "whisper_lang": self.lang.currentData(),
                "use_gpu": self.gpu.isChecked(), "max_parallel": self.par.value(),
                "auto_mirror": self.auto_mirror.isChecked()}

    def _write(self, values: dict) -> bool:
        """Guarda los valores; si falla, los deja como estaban y lo dice sin cerrar."""
        st = self.state.settings
        before = dict(st.data)
        st.data.update(values)
        try:
            st.save()
        except OSError as ex:
            st.data = before
            self.error.setText(f"No se pudieron guardar las preferencias: {ex}. Corrígelo y guarda otra vez.")
            self.error.show()
            return False
        self.error.hide()
        return True

    def _save(self):
        if self._write({**self._general_values(), "mcp": access_to_dict(self.models.access())}):
            self.accept()
