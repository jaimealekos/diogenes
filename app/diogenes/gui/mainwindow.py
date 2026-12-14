"""Ventana principal."""
from __future__ import annotations

import threading
import time
from datetime import datetime

from PySide6.QtCore import QByteArray, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QFileDialog, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QSizePolicy,
                               QPushButton, QSplitter, QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from .. import __version__, paths
from ..core import backup, componentes, drives
from ..core.backup_status import disk_backup_status, library_summary
from ..core.util import fmt_hours, fmt_int, fmt_missing, fmt_size
from . import export as EX
from . import skin as S
from .backup_dialogs import AssignBackupDialog, backups_by_disk
from .common import Toast, html_escape, thumbs
from .dialogs import AddDiskDialog, DiskSheet, SettingsDialog
from .info import InfoPanel
from .job_detail import job_detail_lines, short_name
from .jobs import JobManager, MIRROR_KINDS
from .library_page import LibraryPage
from .pages import BasketsPage, JobsPage, JornadasPage, TagsPage
from .sidebar import Sidebar
from .state import AppState
from .visual_client import VisualClient


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        sk = S.current()
        self.state = AppState()
        self.lib = self.state.lib
        self.jobs = JobManager(self.state, self)
        self._reminded: set[int] = set()
        self.setWindowTitle(f"Diogenes {__version__}")
        self.setWindowIcon(sk.app_icon())
        self.resize(1500, 920)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.setCentralWidget(central)

        # ---------- barra de pestañas
        top = QFrame()
        top.setObjectName("TopBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(8, 3, 8, 3)
        tl.setSpacing(2)
        self.tabs = QButtonGroup(self)
        self.tabs.setExclusive(True)
        for i, name in enumerate(["biblioteca", "jornadas", "cestas", "etiquetas", "trabajos"]):
            b = QPushButton(name)
            b.setObjectName("Tab")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"Alt+{i}")
            self.tabs.addButton(b, i)
            tl.addWidget(b)
            QShortcut(QKeySequence(f"Alt+{i}"), self, activated=lambda i=i: self.show_page(i))
        self.tabs.idClicked.connect(self.show_page)
        self.conn_lab = QLabel()
        self.conn_lab.setTextFormat(Qt.TextFormat.RichText)
        self.conn_lab.setMinimumWidth(10)
        self.conn_lab.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.conn_lab.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        tl.addWidget(self.conn_lab, 1)
        tl.addSpacing(10)
        self.clock = QLabel()
        self.clock.setObjectName("Dim")
        tl.addWidget(self.clock)
        gear = QToolButton()
        gear.setIcon(sk.icon("gear"))
        gear.setToolTip("Preferencias")
        gear.clicked.connect(self.open_settings)
        tl.addWidget(gear)
        tl.setContentsMargins(0, 18, 4, 6)

        # ---------- cuerpo
        self.info = InfoPanel(self.state)
        self.info.basket_cb = self._basket_menu
        self.info.transcribe_cb = self.transcribe
        self.sidebar = Sidebar(self.state, self.jobs)
        self.library = LibraryPage(self.state, self.info)
        self.library.basket_cb = self._basket_menu
        self.library.export_cb = self.export
        self.library.selection_changed.connect(self._selection)
        self.jornadas = JornadasPage(self.state)
        self.baskets = BasketsPage(self.state, self.export)
        self.tags = TagsPage(self.state)
        self.jobs_page = JobsPage(self.state, self.jobs)
        self.pages = QStackedWidget()
        for w in (self.library, self.jornadas, self.baskets, self.tags, self.jobs_page):
            self.pages.addWidget(w)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.addWidget(self.sidebar)
        # libro: la navegación encabeza la página derecha, sobre los resultados
        right = QWidget()
        right.setObjectName("BookRight")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(22, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(top)
        rl.addWidget(self.pages, 1)
        self.split.addWidget(right)
        self.split.addWidget(self.info)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([468, 780, 300])
        self.split.setCollapsible(1, False)
        self.split.setCollapsible(0, False)
        self.split.setCollapsible(2, False)
        self.split.splitterMoved.connect(self._on_split_moved)
        root.addWidget(self.split, 1)

        # ---------- barra de estado
        st = QFrame()
        st.setObjectName("StatusBar")
        sl = QHBoxLayout(st)
        sl.setContentsMargins(0, 0, 8, 0)
        sl.setSpacing(0)
        self.mode_lab = QLabel("BIBLIOTECA")
        self.mode_lab.setObjectName("Mode")
        sl.addWidget(self.mode_lab)
        self.stat_lab = QLabel()
        self.stat_lab.setObjectName("Status")
        self.stat_lab.setTextFormat(Qt.TextFormat.RichText)
        self.stat_lab.setMinimumWidth(10)
        self.stat_lab.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sl.addWidget(self.stat_lab, 1)
        self.right_lab = QLabel()
        self.right_lab.setObjectName("Status")
        self.right_lab.setTextFormat(Qt.TextFormat.RichText)
        self.right_lab.setMinimumWidth(10)
        sl.addWidget(self.right_lab)
        # colofón al pie de la página derecha
        self.mode_lab.hide()
        rl.addWidget(st)

        # ---------- conexiones
        self.sidebar.disk_selected.connect(self.explore_disk)
        self.sidebar.collection_selected.connect(self._collection)
        self.sidebar.all_selected.connect(self._all)
        self.sidebar.add_disk_requested.connect(self.add_disk)
        self.sidebar.disk_sheet_requested.connect(self.disk_sheet)
        self.sidebar.rescan_requested.connect(self.rescan)
        self.sidebar.backup_requested.connect(self._backup_requested)
        self.state.search_requested.connect(self._search_from)
        self.state.open_folder_requested.connect(self._open_folder)
        self.state.catalog_changed.connect(self.update_status)
        self.state.connected_changed.connect(self._on_connected)
        self.state.volume_appeared.connect(self._volume_appeared)
        self.state.backup_pair_ready.connect(self._backup_pair_ready)
        self.jobs.changed.connect(lambda j: self._update_right())
        self.jobs.finished.connect(self._job_finished)
        self.jobs.components_error.connect(lambda msg: self.toast(f"No se pudieron comprobar los componentes: {msg}"))
        self.visual = VisualClient(self.state, self, missing=self.jobs.missing)
        self.visual.error.connect(lambda msg: self.toast(f"Búsqueda visual: {msg}"))
        self.jobs.components_ready.connect(self.visual.refresh)
        self.jobs.components_ready.connect(self.visual.warmup)
        self.library.visual_client = self.visual
        self.library.mascot = self.sidebar.mascot

        self._clock = QTimer(self)
        self._clock.timeout.connect(lambda: self.clock.setText(datetime.now().strftime("%H:%M")))
        self._clock.start(5000)
        self.clock.setText(datetime.now().strftime("%H:%M"))
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._periodic)
        self._status_timer.start(5000)

        self.show_page(0)
        self._restore()
        self.state.poll(force=True)
        self.update_status()
        self.library.run_query("")
        QTimer.singleShot(1500, self._auto_backup)
        QTimer.singleShot(1500, self._check_components)
        QTimer.singleShot(800, self._welcome)
        QTimer.singleShot(6000, self.visual.warmup)

    # ------------------------------------------------------------------ navegación
    def show_page(self, i):
        self.pages.setCurrentIndex(i)
        b = self.tabs.button(i)
        if b:
            b.setChecked(True)
        if hasattr(self, "sidebar") and hasattr(self.sidebar.mascot, "set_page"):
            self.sidebar.mascot.set_page(i)
        names = ["BIBLIOTECA", "JORNADAS", "CESTAS", "ETIQUETAS", "TRABAJOS"]
        self.mode_lab.setText(names[i])
        was = self.info.isVisible()
        if was and i != 0:
            self._on_split_moved()
        self.info.setVisible(i == 0)

        if i == 2:
            self.baskets.reload()
        if i == 3:
            self.tags.reload()

    def _search_from(self, text):
        self.show_page(0)
        self.sidebar.clear_selection()
        self.library.scope = ""
        self.library.run_query(text)

    def _open_folder(self, fid):
        self.show_page(0)
        self.library.explore(fid)

    def explore_disk(self, did):
        self.show_page(0)
        self.sidebar.select_disk(did)
        self.library.explore(None, disk_id=did)

    def _collection(self, cid):
        self.show_page(0)
        name = next((c["name"] for c in self.lib.collections() if c["id"] == cid), "")
        self.library.scope = f'--col "{name}"'
        self.library.run_query(self.library.prompt.text().strip() if self.library.mode == "search" else "")

    def _all(self):
        self.show_page(0)
        self.library.scope = ""
        self.library.run_query(self.library.prompt.text().strip() if self.library.mode == "search" else "")

    def _selection(self, sel):
        if sel is None:
            self.info.show_empty()
            return
        k, o = sel
        if k == "file":
            self.info.show_file(o)
        elif k == "folder":
            self.info.show_folder(o)
        else:
            self.info.show_multi(o)

    # ------------------------------------------------------------------ estado
    def update_status(self):
        sk = S.current()
        t = self.lib.totals()
        b = lambda v: f'<b style="color:{sk.hex("fg_strong")}">{v}</b>'
        sep = f' <span style="color:{sk.hex("dd")}">│</span> '
        text = (
            f'{b(t["disks"])} disco{"s" if t["disks"] != 1 else ""} · {b(t["collections"])} '
            f'colecci{"ones" if t["collections"] != 1 else "ón"}' + sep +
            f'{b(fmt_int(t["files"]))} ficheros' + sep +
            f'{b(fmt_size(t["size"]))} · {b(fmt_hours(t["secs"]))} de material')
        grouped = backups_by_disk(self.lib)
        summary = library_summary(self.lib.disks(), grouped, datetime.now())
        if summary.text:
            text += sep + f'<span style="color:{sk.hex("accent2")}">{summary.text}</span>'
        self.stat_lab.setText(text)
        self._update_right()
        self._on_connected()

    def _update_right(self):
        sk = S.current()
        act = [j for j in self.jobs.pending()]
        if act:
            j = act[0]
            more = f" (+{len(act) - 1})" if len(act) > 1 else ""
            pct = f" {int(j.frac * 100)}%" if j.total else ""
            cur = f" · {html_escape(short_name(j.current))}" if j.current else ""
            cur_pct = f" {int(j.cur_frac * 100)} %" if j.cur_frac is not None else ""
            self.right_lab.setText(f'<span style="color:{sk.hex("accent2")}">⚙ {html_escape(j.title)}{pct}'
                                   f'{cur}{cur_pct}{more}</span>')
            self.right_lab.setToolTip("\n".join(job_detail_lines(j, time.time())))
        else:
            self.right_lab.setText(f'<span style="color:{sk.hex("dim")}">índice ok</span>')
            self.right_lab.setToolTip("")

    def _on_connected(self):
        sk = S.current()
        n = len(self.state.connected)
        unknown = self.state.unknown_volumes()
        txt = (f'<span style="color:{sk.hex("accent")}">● <b>{n}</b> disco{"s" if n != 1 else ""} conectado'
               f'{"s" if n != 1 else ""}</span>')
        if unknown:
            txt += f' <span style="color:{sk.hex("accent2")}">· {len(unknown)} sin catalogar</span>'
        self.conn_lab.setText(txt)
        self.jobs.retry_waiting()
        for did, v in self.state.connected.items():
            self.lib.touch_disk(did, v)
        for bid, v in self.state.backups_connected.items():
            self.lib.touch_backup(bid, v)

    def _periodic(self):
        if self.jobs.active():
            self.update_status()
        for did, v in self.state.connected.items():
            self.lib.touch_disk(did, v)
        for bid, v in self.state.backups_connected.items():
            self.lib.touch_backup(bid, v)

    def _welcome(self):
        sk = S.current()
        if not self.lib.disks():
            self.sidebar.mascot.say("El catálogo está vacío. Conecta un disco y pulsa «añadir disco» "
                                    "para escanearlo.", 20000)

    def _volume_appeared(self, vol, disk):
        sk = S.current()
        if disk is not None:
            # puertos USB flojos: si estaba conectado hace un momento, no molestar
            try:
                gone = (datetime.now() - datetime.strptime(disk["last_seen"][:19], "%Y-%m-%d %H:%M:%S")).total_seconds()
            except Exception:
                gone = 1e9
            if gone < 180:
                return
            backups = self.lib.backups(disk["id"])
            status = disk_backup_status(disk, backups, datetime.now())
            backup_on = any(self.state.backups_connected.get(b["id"]) is not None for b in backups)
            reminded = ""   # texto del recordatorio, si toca: sustituye al saludo del disco
            if status.remind and not backup_on and disk["id"] not in self._reminded:
                msg = (f"La copia de «{disk['name']}» no está al día ({status.text}). "
                       f"Conecta su disco de copia.")
                self.sidebar.mascot.say(msg)
                self.sidebar.mascot.event_("copia_pendiente")
                self._reminded.add(disk["id"])
                reminded = msg
            days = 0
            try:
                days = (datetime.now() - datetime.strptime(disk["last_seen"][:10], "%Y-%m-%d")).days
            except Exception:
                pass
            msg = sk.msg("disk_known", name=disk["name"], days=days) if days > 1 else \
                sk.msg("disk_known_today", name=disk["name"])
            if not reminded:
                self.sidebar.mascot.say(msg)
            self.sidebar.mascot.event_("conectado")
            if self.state.settings["auto_rescan"]:
                self.rescan(disk["id"])
                if reminded:
                    self.toast(reminded)
            else:
                self.toast(reminded or msg, "re-escanear cambios", lambda: self.rescan(disk["id"]))
        elif vol.external:
            msg = sk.msg("disk_new", letter=vol.letter, label=vol.label or "sin etiqueta")
            self.sidebar.mascot.say(msg)
            self.sidebar.mascot.event_("nuevo")
            self.toast(msg, "añadir disco", self.add_disk)

    def toast(self, text, action=None, cb=None):
        Toast(self.centralWidget(), text, action, cb)

    # ------------------------------------------------------------------ discos
    def add_disk(self):
        dlg = AddDiskDialog(self.state, self)
        if not dlg.exec() or not dlg.result_data:
            return
        d = dlg.result_data
        v = d["volume"]
        if d["known"]:
            did = d["known"]["id"]
            self.lib.update_disk(did, opt_whisper=int(d["whisper"]), opt_visual=int(d["visual"]))
            if not v.uuid:
                u = drives.write_id_file(v.root, d["known"]["uuid"], d["known"]["name"])
                if u and not d["known"]["uuid"]:
                    self.lib.update_disk(did, uuid=u)
        else:
            u = v.uuid or drives.write_id_file(v.root, None, d["name"])
            did = self.lib.add_disk(v, d["name"], d["collection_id"], d["whisper"], d["visual"], u)
        self.state.poll(force=True)
        self.state.catalog_changed.emit()
        self.jobs.add("scan", did, d["name"])
        self.sidebar.mascot.say(f"Escaneando «{d['name']}»: primero la estructura de carpetas, después las miniaturas.")
        self.explore_disk(did)

    def rescan(self, did):
        d = self.lib.disk(did)
        if d:
            self.jobs.add("scan", did, d["name"])

    def _backup_requested(self, did):
        if not self.lib.backups(did):
            AssignBackupDialog(self.state, self.jobs, did, self).exec()
        else:
            self.disk_sheet(did)

    def _backup_pair_ready(self, did, bid):
        d = self.lib.disk(did)
        if d:
            self.jobs.add("mirror-check", did, d["name"], backup_id=bid)

    def disk_sheet(self, did):
        dlg = DiskSheet(self.state, self.jobs, did, self)
        dlg.exec()
        if dlg.deleted:
            self.library.run_query("")
        self.update_status()

    def transcribe(self, did, ids=None):
        d = self.lib.disk(did)
        if d:
            self.jobs.add("whisper", did, d["name"], files=ids)
            self.toast("Transcripción en cola.")

    def _job_finished(self, j):
        sk = S.current()
        self.update_status()
        self.state.catalog_changed.emit()
        self.library.model.refresh_rows()
        if j.kind in ("scan", "analyze") and j.state == "hecho":
            d = self.lib.disk(j.disk_id)
            if j.kind == "scan" and not j.structure_only:
                self.sidebar.mascot.say(sk.msg("scan_done"))
                self.sidebar.mascot.event_("terminado")
                self.toast(f"«{j.disk_name}» catalogado: {j.message}")
            if d and d["opt_visual"]:
                self.jobs.add("visual", d["id"], d["name"])
            if d and d["opt_whisper"]:
                self.jobs.add("whisper", d["id"], d["name"])
            if self.library.mode == "explore":
                self.library.explore(self.library.folder_id)
        elif j.kind == "visual" and j.state == "hecho":
            self.visual.reload()
        elif j.kind in MIRROR_KINDS:
            self._mirror_finished(j)
        elif j.state == "error":
            self.sidebar.mascot.event_("duda")
            if j.kind == "componentes":
                self.toast(f"No se pudieron descargar los componentes: {j.message[:200]}",
                           "reintentar", self.jobs.retry_components)
            else:
                self.toast(f"Error en {j.title}: {j.message[:200]}")

    def _mirror_finished(self, j):
        r = j.result or {}
        name = j.disk_name
        b = self.lib.backup(j.backup_id)
        label = (b["label"] if b is not None and b["label"] else "disco de copia")
        if j.state == "error":
            self.sidebar.mascot.event_("duda")
            self.toast(f"Copia de «{name}»: {j.message}")
            return
        if j.state != "hecho":
            return
        if j.kind == "mirror-check":
            if r.get("state") == "pending":
                missing = fmt_missing(r.get("missing_files", 0), r.get("missing_bytes", 0))
                msg = f"{missing[0].upper()}{missing[1:]} en la copia de «{name}» ({label})."
                self.sidebar.mascot.event_("copia_pendiente")
                if self.state.settings["auto_mirror"]:
                    self.jobs.add("mirror-copy", j.disk_id, name, backup_id=j.backup_id)
                    self.toast(f"Completando la copia de «{name}»: {missing}.")
                else:
                    self.sidebar.mascot.say(msg)
                    self.toast(msg, "completar copia",
                               lambda: self.jobs.add("mirror-copy", j.disk_id, name, backup_id=j.backup_id))
            elif r.get("state") == "ok":
                self.sidebar.mascot.event_("copia_al_dia")
                self.sidebar.mascot.say(f"La copia de «{name}» está al día.")
        elif j.kind == "mirror-copy":
            msg = (f"Copia de «{name}» completada: {fmt_int(r.get('copied', 0))} ficheros "
                   f"({fmt_size(r.get('copied_bytes', 0))}).")
            if r.get("failed"):
                msg += f" {fmt_int(r['failed'])} no se pudieron copiar; mira la ficha."
            else:
                self.sidebar.mascot.event_("copia_al_dia")
                self.sidebar.mascot.say(f"La copia de «{name}» está al día.")
            self.toast(msg)
        elif j.kind == "mirror-verify":
            self.toast(j.message)
        elif j.kind == "mirror-empty-trash":
            self.toast(f"Retirados vaciados: {fmt_size(r.get('freed', 0))}.")

    # ------------------------------------------------------------------ cestas / exportar
    def baskets_changed(self):
        self.baskets.reload()

    def _basket_menu(self, ids):
        from PySide6.QtWidgets import QInputDialog, QMenu
        from PySide6.QtGui import QCursor
        m = QMenu(self)
        for b in self.lib.baskets():
            m.addAction(f"{b['name']} ({b['n']})", lambda bid=b["id"]: self._to_basket(bid, ids))
        m.addSeparator()
        m.addAction("nueva cesta…", lambda: self._to_basket(None, ids))
        m.exec(QCursor.pos())

    def _to_basket(self, bid, ids):
        self.library._to_basket(bid, ids)

    def export(self, fmt, ids, title=None):
        ext = {"csv": "CSV (*.csv)", "xlsx": "Excel (*.xlsx)", "pdf": "PDF (*.pdf)"}[fmt]
        name = (title or "diogenes") + f"_{datetime.now():%Y%m%d}.{fmt}"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar", name, ext)
        if path:
            self.sidebar.mascot.event_("copia")
        if not path:
            return
        try:
            self.setCursor(Qt.CursorShape.WaitCursor)
            if fmt == "csv":
                EX.export_csv(self.lib, ids, path)
            elif fmt == "xlsx":
                EX.export_xlsx(self.lib, ids, path, title or "Diogenes")
            else:
                EX.export_pdf(self.lib, ids, path, title or "Diogenes · selección")
            self.toast(f"Exportado: {path}", "abrir", lambda: __import__("os").startfile(path))
        except Exception as ex:
            QMessageBox.warning(self, "Exportar", f"No se pudo exportar:\n{ex}")
        finally:
            self.unsetCursor()

    def export_disk_sheet(self, did):
        d = self.lib.disk(did)
        path, _ = QFileDialog.getSaveFileName(self, "Ficha del disco", f"ficha_{d['name']}.pdf", "PDF (*.pdf)")
        if path:
            EX.export_disk_sheet(self.lib, did, path)
            self.toast(f"Ficha guardada: {path}", "abrir", lambda: __import__("os").startfile(path))

    # ------------------------------------------------------------------ copias
    def backup_now(self, silent=False):
        dest = self.state.settings["backup_dir"]
        if not silent:
            self.sidebar.mascot.event_("copia")

        def work():
            try:
                backup.backup()
                if dest:
                    from pathlib import Path
                    backup.backup(Path(dest), keep=10)
                self.state.settings["last_backup"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                ok = True
            except Exception as ex:
                ok = ex
            QTimer.singleShot(0, lambda: (not silent or ok is not True) and self.toast(
                "Copia del catálogo hecha." if ok is True else f"Copia fallida: {ok}"))

        threading.Thread(target=work, daemon=True).start()

    def _auto_backup(self):
        days = int(self.state.settings["auto_backup_days"] or 0)
        if not days or not self.lib.disks():
            return
        last = self.state.settings["last_backup"]
        try:
            age = (datetime.now() - datetime.strptime(last[:10], "%Y-%m-%d")).days if last else 999
        except Exception:
            age = 999
        if age >= days:
            self.backup_now(silent=True)

    def _check_components(self):
        """Si falta algún componente, se descarga solo como un trabajo más."""
        try:
            missing = self.jobs.missing("all")
        except componentes.ComponentError as ex:
            self.toast(f"No se pudieron comprobar los componentes: {ex}")
            return
        if missing:
            self.jobs.add("componentes", 0, "programa")

    def open_settings(self):
        SettingsDialog(self.state, self).exec()

    # ------------------------------------------------------------------ ventana
    def _restore(self):
        """Posición y tamaño de la ventana (también maximizada). Los anchos de paneles van en showEvent."""
        g = self.state.settings["geometry"]
        if g:
            try:
                self.restoreGeometry(QByteArray.fromBase64(g.encode()))
            except Exception:
                pass
        lay = self.state.settings.get("layout") or {}
        default = [468, 780, 300]
        sizes = lay.get(self._main_key()) or default
        self._info_w = max(160, int(sizes[2] if len(sizes) > 2 and sizes[2] else 370))
        self._pending_layout = lay

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "_pending_layout", None) is not None:
            lay, self._pending_layout = self._pending_layout, None
            QTimer.singleShot(0, lambda: self._apply_layout(lay))

    def _apply_layout(self, lay):
        main = lay.get(self._main_key())
        if main and len(main) == 3:
            side, center = int(main[0]), int(main[1])
            self.split.setSizes([side, center, self._info_w])
        for key, sp in (("baskets", self.baskets.split), ("jornadas_h", self.jornadas.hsplit),
                        ("jornadas_v", self.jornadas.left)):
            v = lay.get(key)
            if v and len(v) == sp.count() and sum(v) > 0:
                sp.setSizes([int(x) for x in v])
                if key == "jornadas_v":
                    self.jornadas.user_sized = True

    def _on_split_moved(self, *_):
        s = self.split.sizes()
        if self.info.isVisible() and s[2] > 40:
            self._info_w = s[2]

    def _layout_state(self) -> dict:
        s = self.split.sizes()  # QSplitter conserva el ancho del panel oculto
        info = s[2] if s[2] > 40 else self._info_w
        saved = dict(self.state.settings.get("layout") or {})
        saved.update({self._main_key(): [s[0], max(200, s[1]), info],
                "baskets": self.baskets.split.sizes(),
                "jornadas_h": self.jornadas.hsplit.sizes(),
                "jornadas_v": self.jornadas.left.sizes()})
        return saved

    @staticmethod
    def _main_key() -> str:
        """Anchos de los paneles de la disposición del libro."""
        return "main_libro"

    def closeEvent(self, e):
        act = self.jobs.active()
        if act:
            r = QMessageBox.question(
                self, "Trabajos en marcha",
                f"Hay {len(act)} trabajo(s) en marcha. Si sales se detendrán y podrás continuarlos más tarde "
                f"desde «trabajos» (no se pierde nada). ¿Salir?")
            if r != QMessageBox.StandardButton.Yes:
                e.ignore()
                return
        self.state.settings.data["geometry"] = bytes(self.saveGeometry().toBase64()).decode()
        self.state.settings.data["layout"] = self._layout_state()
        self.state.settings.data.pop("splitter", None)
        self.state.settings.save()
        self.jobs.stop_all()
        self.visual.shutdown()
        super().closeEvent(e)
