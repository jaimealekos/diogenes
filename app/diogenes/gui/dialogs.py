"""Diálogos: añadir disco, ficha de disco, preferencias."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QSizePolicy, QSpacerItem, QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from ..core import drives
from ..core.util import KIND_LABEL, fmt_date, fmt_dur, fmt_hours, fmt_int, fmt_size
from . import skin as S
from .backup_dialogs import BackupSection
from .common import ascii_bar, button, head, html_escape, label
from .disk_tasks import PENDING_LABEL, disk_task_views

# Línea en blanco que separa los bloques de texto de la ficha del disco.
SHEET_GAP = "<p style=\"margin:0\">&nbsp;</p>"


def _frame_dialog(d: QDialog, title: str, w: int = 640, h: int = 480):
    d.setWindowTitle(title)
    d.resize(w, h)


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
        l2.addWidget(head("discos encontrados"))
        self.list = QListWidget()
        self.list.setSpacing(4)
        self.list.currentRowChanged.connect(self._picked)
        l2.addWidget(self.list, 1)
        self.show_internal = QCheckBox("mostrar también discos internos")
        self.show_internal.toggled.connect(self._fill)
        rl = QHBoxLayout()
        rl.addWidget(self.show_internal)
        rl.addStretch(1)
        rl.addWidget(button("buscar otra vez", "refresh", cb=self.start))
        l2.addLayout(rl)
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        self.name = QLineEdit()
        self.coll = QComboBox()
        self.coll.setEditable(False)
        self.whisper = QCheckBox("transcribir el audio con Whisper al terminar (necesita el disco conectado)")
        self.visual = QCheckBox("preparar búsqueda visual por contenido (usa las miniaturas)")
        self.whisper.setChecked(True)
        self.visual.setChecked(True)
        form.addRow("nombre", self.name)
        form.addRow("colección", self.coll)
        form.addRow("además", self.whisper)
        form.addRow("", self.visual)
        l2.addLayout(form)
        self.est = QLabel()
        self.est.setObjectName("Dim")
        self.est.setWordWrap(True)
        l2.addWidget(self.est)
        self.stack.addWidget(p2)

        bl = QHBoxLayout()
        bl.addStretch(1)
        self.cancel = button("cancelar", cb=self.reject)
        self.go = button("indexar ▶", obj="Primary", cb=self._accept)
        self.go.setEnabled(False)
        bl.addWidget(self.cancel)
        bl.addWidget(self.go)
        lay.addLayout(bl)
        self.vols = []
        self.k = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._anim)
        self._fill_collections()
        self.start()

    def _set_step(self, n):
        sk = S.current()
        parts = []
        for i, t in enumerate(["1 · detectar", "2 · nombrar", "3 · indexar"], 1):
            c = sk.hex("accent") if i == n else (sk.hex("dim") if i > n else sk.hex("accent2"))
            parts.append(f'<span style="color:{c}">{t}</span>')
        self.steps.setText(f' <span style="color:{sk.hex("dd")}">────</span> '.join(parts))

    def _fill_collections(self):
        self.coll.clear()
        for c in self.lib.collections():
            self.coll.addItem(c["name"], c["id"])
        self.coll.addItem("+ nueva colección…", -1)
        self.coll.activated.connect(self._coll_pick)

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
        frames = ["   .*.            ", "  .*#*.           ", "      .*.         ", "         .*.      ",
                  "           .*#*.  ", "            .*.   ", "        .*.       ", "     .*.          "]
        f = frames[self.k % len(frames)]
        drive = "┌──────────┐  ┌──────────┐\n│ ▄▄▄▄  ◦  │  │ ▄▄▄▄  ◦  │\n└──────────┘  └──────────┘\n    USB 1         USB 2"
        self.lantern.setText(f'<pre style="color:{sk.hex("accent2")}">{html_escape(f)}</pre>'
                             f'<pre style="color:{sk.hex("dim")}">{html_escape(drive)}</pre>')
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
            status = (f'<span style="color:{sk.hex("accent2")}">ya catalogado como «{html_escape(known["name"])}»'
                      f' · se re-escanearán solo los cambios</span>' if known else
                      f'<span style="color:{sk.hex("accent")}">nuevo · no está en el catálogo</span>')
            html = (f'<span style="color:{sk.hex("info")}">▄▄▄ </span><b>{v.letter}\\ {html_escape(v.label or "(sin etiqueta)")}</b>'
                    f'&nbsp;&nbsp;<span style="color:{sk.hex("dim")}">{html_escape(v.model or v.bus or "")} · '
                    f'{fmt_size(v.total)} · {v.fs} · {fmt_size(used)} usados · {"externo" if v.external else "interno"}</span><br>'
                    f'&nbsp;&nbsp;&nbsp;&nbsp;{status}')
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
            self.est.setText("No encuentro discos externos. Pincha uno y pulsa «buscar otra vez». "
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
            self.go.setText("re-escanear cambios ▶")
            n = self.lib.con.execute("SELECT COUNT(*) FROM files WHERE disk_id=?", (known["id"],)).fetchone()[0]
            self.est.setText(f"Ya conozco este disco ({fmt_int(n)} ficheros). "
                             f"Solo se analizará lo nuevo o modificado.")
        else:
            self.name.setText(v.label or f"Disco {v.letter[0]}")
            self.name.setEnabled(True)
            self.coll.setEnabled(True)
            self.go.setText("indexar ▶")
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
                            "whisper": self.whisper.isChecked(), "visual": self.visual.isChecked()}
        self.accept()


class DiskSheet(QDialog):
    """Ficha completa de un disco."""

    def __init__(self, state, jobs, disk_id, parent=None):
        super().__init__(parent)
        self.state = state
        self.jobs = jobs
        self.lib = state.lib
        self.did = disk_id
        _frame_dialog(self, "Ficha del disco", 760, 640)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(16, 14, 16, 14)
        self.body = QLabel()
        self.body.setTextFormat(Qt.TextFormat.RichText)
        self.body.setWordWrap(True)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form = QFormLayout()
        self.name = QLineEdit()
        self.coll = QComboBox()
        for c in self.lib.collections():
            self.coll.addItem(c["name"], c["id"])
        self.notes = QPlainTextEdit()
        self.notes.setFixedHeight(60)
        self.notes.setPlaceholderText("dónde está guardado, estado, observaciones…")
        self.wh = QCheckBox("transcribir con Whisper")
        self.vi = QCheckBox("búsqueda visual")
        form.addRow("nombre", self.name)
        form.addRow("colección", self.coll)
        form.addRow("notas", self.notes)
        line = QFontMetrics(S.current().font()).lineSpacing()
        form.addItem(QSpacerItem(0, line, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed))
        ol = QHBoxLayout()
        ol.addWidget(self.wh)
        ol.addWidget(self.vi)
        ol.addStretch(1)
        form.addRow("opciones", ol)
        self.lay.addWidget(self.body)
        self.lay.addSpacing(line)
        self.lay.addLayout(form)
        self.lay.addSpacing(line)
        acts = QHBoxLayout()
        self.b_rescan = button("re-escanear cambios", "refresh", cb=lambda: self._act("scan"))
        self.b_thumbs = button("completar miniaturas", "photo", cb=lambda: self._act("analyze"))
        self.b_whisper = button("transcribir disco", "wave", cb=lambda: self._act("whisper"))
        self.b_visual = button("búsqueda visual", "eye", cb=lambda: self._act("visual"))
        for b in (self.b_rescan, self.b_thumbs, self.b_whisper, self.b_visual):
            acts.addWidget(b)
        self.lay.addLayout(acts)
        self.backup_section = BackupSection(state, jobs, disk_id, self)
        self.lay.addWidget(self.backup_section)
        acts2 = QHBoxLayout()
        acts2.addWidget(button("imprimir ficha / etiqueta (PDF)", "print", cb=self._print))
        acts2.addWidget(button("explorar", "folder", cb=self._explore))
        acts2.addStretch(1)
        acts2.addWidget(button("quitar del catálogo", "trash", obj="Danger", cb=self._delete))
        self.lay.addLayout(acts2)
        self.lay.addSpacing(2 * line)
        bl = QHBoxLayout()
        bl.addStretch(1)
        bl.addWidget(button("guardar y cerrar", "check", obj="Primary", cb=self._save))
        self.lay.addLayout(bl)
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
                stale = (f'{SHEET_GAP}<p style="color:{sk.hex("accent2")}">⚠ Lleva {days // 365} años sin conectarse. '
                         f'Los discos duros parados conviene encenderlos de vez en cuando.</p>')
        except (TypeError, ValueError):   # sin fecha de última conexión
            pass
        bd, live = self._facts
        rows = "".join(
            f'<tr><td style="color:{sk.hex("dim")}; padding-right:16px">{KIND_LABEL.get(r["kind"], r["kind"])}</td>'
            f'<td align="right" style="padding-right:16px">{fmt_int(r["c"])}</td>'
            f'<td align="right" style="padding-right:16px">{fmt_size(r["s"])}</td>'
            f'<td align="right" style="color:{sk.hex("dim")}">{fmt_dur(r["d"], True) if r["d"] else ""}</td></tr>'
            for r in bd)
        pend = self.lib.disk_pending(self.did)
        views = disk_task_views(pend, bool(on), self.did, self.jobs.jobs)
        pend_txt = " · ".join(
            f'{fmt_int(views[k].pending)} {PENDING_LABEL[k]}' +
            (f' ({html_escape(views[k].status)})' if views[k].state in ("running", "paused", "queued", "error") else "")
            for k in ("analyze", "whisper", "visual"))
        state_txt = (f'<span style="color:{sk.hex("accent")}">● conectado en {on}</span>' if on else
                     f'<span style="color:{sk.hex("dd")}">○ desconectado</span>')
        self.body.setText(
            f'<pre style="color:{sk.hex("info")}">{html_escape(sk.ascii.get("drive", ""))}</pre>'
            f'<p><b style="color:{sk.hex("fg_strong")}">{html_escape(d["name"])}</b> &nbsp; {state_txt}</p>'
            f'<p style="color:{sk.hex("dim")}">etiqueta {html_escape(d["label"] or "—")} · nº serie {d["serial"]} · '
            f'{d["fs"] or ""} · {html_escape(d["model"] or "")}</p>'
            f'<p><span style="color:{sk.hex("accent")}">[{ascii_bar(frac, 30)}]</span> '
            f'{fmt_size(used)} / {fmt_size(d["total_bytes"])}</p>'
            f'<p>{fmt_int(live["files"])} ficheros · {fmt_size(live["size"])} · '
            f'<b>{fmt_hours(live["secs"])}</b> de material · rodado entre {fmt_date(live["date_min"])} y '
            f'{fmt_date(live["date_max"])}</p>'
            f'<p style="color:{sk.hex("dim")}">cámaras: {html_escape(live["cameras"] or "—")}</p>'
            f'{SHEET_GAP}<table cellspacing="0" cellpadding="2">{rows}</table>{SHEET_GAP}'
            f'<p style="color:{sk.hex("dim")}">añadido {d["added"] or "—"} · último escaneo {d["last_scan"] or "—"} · '
            f'visto por última vez {d["last_seen"] or "—"}</p>{SHEET_GAP}'
            f'<p style="color:{sk.hex("dim")}">pendiente: {pend_txt}</p>' + stale)
        for kind, b in (("scan", self.b_rescan), ("analyze", self.b_thumbs),
                        ("whisper", self.b_whisper), ("visual", self.b_visual)):
            v = views[kind]
            b.setEnabled(v.action is not None)
            b.setText(v.button_text)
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
                             opt_whisper=int(self.wh.isChecked()), opt_visual=int(self.vi.isChecked()))
        self.state.catalog_changed.emit()
        self.accept()

    def _explore(self):
        self._save()
        self.parent().explore_disk(self.did)

    def _print(self):
        self.parent().export_disk_sheet(self.did)

    def _delete(self):
        if self.jobs.busy_disk(self.did):
            QMessageBox.information(self, "Disco ocupado", "Hay un escaneo en marcha en este disco. Páralo primero.")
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
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        st = state.settings
        _frame_dialog(self, "Preferencias", 620, 460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.addWidget(head("preferencias"))
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        self.threads = QSpinBox()
        self.threads.setRange(1, 8)
        self.threads.setValue(int(st["scan_threads"] or 3))
        form.addRow("hilos de escaneo", self.threads)
        self.par = QSpinBox()
        self.par.setRange(1, 3)
        self.par.setValue(int(st["max_parallel"] or 1))
        self.par.setToolTip("1 = prudente: un trabajo pesado cada vez (recomendado)")
        form.addRow("trabajos a la vez", self.par)
        bl = QHBoxLayout()
        self.backup = QLineEdit(st["backup_dir"] or "")
        self.backup.setPlaceholderText("carpeta extra para copias del catálogo (otro disco, nube…)")
        bl.addWidget(self.backup, 1)
        bl.addWidget(button("…", cb=self._pick))
        form.addRow("copias del catálogo", bl)
        self.days = QSpinBox()
        self.days.setRange(0, 90)
        self.days.setValue(int(st["auto_backup_days"] or 7))
        self.days.setSuffix(" días (0 = nunca)")
        form.addRow("copia automática cada", self.days)
        self.lang = QComboBox()
        for code, name in (("es", "español"), ("auto", "detectar"), ("en", "inglés"), ("ca", "catalán"),
                           ("fr", "francés"), ("ar", "árabe"), ("tr", "turco"), ("uk", "ucraniano")):
            self.lang.addItem(name, code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(st["whisper_lang"])))
        form.addRow("idioma de las entrevistas", self.lang)
        self.gpu = QCheckBox("usar la tarjeta gráfica (NVIDIA) para Whisper (desactívalo si el equipo se cuelga)")
        self.gpu.setChecked(bool(st["use_gpu"]))
        form.addRow("", self.gpu)
        self.auto_mirror = QCheckBox("completar las copias de seguridad sin preguntar")
        self.auto_mirror.setChecked(bool(st["auto_mirror"]))
        form.addRow("", self.auto_mirror)
        lay.addLayout(form)
        lay.addStretch(1)
        b = QHBoxLayout()
        b.addWidget(button("hacer copia ahora", "backup", cb=self._backup_now))
        b.addStretch(1)
        b.addWidget(button("cancelar", cb=self.reject))
        b.addWidget(button("guardar", "check", obj="Primary", cb=self._save))
        lay.addLayout(b)

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta para copias del catálogo", self.backup.text())
        if d:
            self.backup.setText(d)

    def _backup_now(self):
        self._save(close=False)
        self.parent().backup_now()

    def _save(self, close=True):
        st = self.state.settings
        st.data.update({"scan_threads": self.threads.value(), "backup_dir": self.backup.text().strip(),
                        "auto_backup_days": self.days.value(), "whisper_lang": self.lang.currentData(),
                        "use_gpu": self.gpu.isChecked(), "max_parallel": self.par.value(),
                        "auto_mirror": self.auto_mirror.isChecked()})
        st.save()
        if close:
            self.accept()
