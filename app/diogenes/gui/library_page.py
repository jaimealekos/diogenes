"""Página Biblioteca: campo de búsqueda, resultados y explorador de carpetas."""
from __future__ import annotations

import time
from types import SimpleNamespace

from PySide6.QtCore import QItemSelectionModel, QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (QBoxLayout, QCompleter, QDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPushButton, QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from ..core import query as Q
from ..core.util import fmt_dur, fmt_int, fmt_size
from . import skin as S
from .advanced_search import AdvancedSearchDialog
from .appearance import set_icon
from .common import html_escape, label
from .name_search import NameSearchDialog
from .results import GridView, ListView, ResultsModel

TEXT_BLOCK_TITLE = "por nombre y texto"
VISUAL_BLOCK_TITLE = "por contenido de la imagen"


class PromptEdit(QLineEdit):
    """Línea de órdenes con historial (flechas arriba/abajo) y autocompletado."""
    submitted = Signal(str)

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.setObjectName("Prompt")
        self.hist: list[str] = list(settings["history"] or [])
        self.pos = len(self.hist)
        self.returnPressed.connect(self._submit)
        self.words = QStringListModel()
        comp = QCompleter(self.words, self)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        comp.setFilterMode(Qt.MatchFlag.MatchStartsWith)
        self._comp = comp
        comp.setWidget(self)
        comp.activated.connect(self._insert_completion)
        self.textEdited.connect(self._maybe_complete)
        self.setPlaceholderText('Buscar, p. ej. manifestación --desde 2014')

    def set_vocab(self, words):
        self.words.setStringList(sorted(set(words)))

    def _current_word(self):
        t = self.text()[:self.cursorPosition()]
        i = max(t.rfind(" "), -1)
        return t[i + 1:]

    def _maybe_complete(self, _):
        w = self._current_word()
        if len(w) >= 2 and (w.startswith("--") or w.startswith("#")):
            self._comp.setCompletionPrefix(w)
            if self._comp.completionCount():
                self._comp.complete()
                return
        self._comp.popup().hide()

    def _insert_completion(self, text):
        cur = self.cursorPosition()
        t = self.text()
        start = t[:cur].rfind(" ") + 1
        new = t[:start] + text + " " + t[cur:]
        self.setText(new)
        self.setCursorPosition(start + len(text) + 1)

    def _submit(self):
        if self._comp.popup().isVisible():
            return
        t = self.text().strip()
        if t and (not self.hist or self.hist[-1] != t):
            self.hist.append(t)
            self.hist = self.hist[-200:]
            self.settings["history"] = self.hist
        self.pos = len(self.hist)
        self.submitted.emit(t)

    def keyPressEvent(self, e):
        if self._comp.popup().isVisible():
            return super().keyPressEvent(e)
        if e.key() == Qt.Key.Key_Up and self.hist:
            self.pos = max(0, self.pos - 1)
            self.setText(self.hist[self.pos])
            return
        if e.key() == Qt.Key.Key_Down and self.hist:
            self.pos = min(len(self.hist), self.pos + 1)
            self.setText(self.hist[self.pos] if self.pos < len(self.hist) else "")
            return
        if e.key() == Qt.Key.Key_Escape:
            self.clear()
            self.submitted.emit("")
            return
        super().keyPressEvent(e)


BAR_MIN_W = 860                # con menos ancho, el recuento y las herramientas van en dos filas


class LibraryPage(QWidget):
    selection_changed = Signal(object)   # ("file", row) | ("folder", row) | ("multi", ids) | None

    def __init__(self, state, info, parent=None):
        super().__init__(parent)
        self.state = state
        self.lib = state.lib
        self.info = info
        self.setObjectName("Pane")
        self.mode = "search"         # search | explore
        self.folder_id = None
        self.last_query = ""
        self.scope = ""              # filtro implícito (colección)
        self._pending_visual = None
        self._searched_folder = None  # carpeta de «Buscar todo lo de esta carpeta» y su orden
        self._folder_order = ""
        self.visual_client = None
        self.mascot = None           # panel de Diógenes: recibe «buscando» y «sin_resultados»
        self._search_gen = 0         # descarta respuestas visuales de búsquedas anteriores
        sk = S.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(8)

        # --- línea de órdenes
        self.pbox = QFrame()
        self.pbox.setObjectName("PromptBox")
        pl = QHBoxLayout(self.pbox)
        pl.setContentsMargins(0, 6, 0, 6)
        pl.setSpacing(8)
        self.ps1 = QLabel()
        self.ps1.setPixmap(sk.pixmap("search", sk.hex("text-secondary"), 16))
        self.ps1.setScaledContents(True)
        self.ps1.setFixedSize(16, 16)
        pl.addWidget(self.ps1)
        self.prompt = PromptEdit(state.settings)
        self.prompt.submitted.connect(self.run_query)
        pl.addWidget(self.prompt, 1)
        self.name_btn = QToolButton()
        self.name_btn.setText("Nombre")
        self.name_btn.setToolTip("Buscar rápido por nombre de fichero o carpeta (Ctrl+F)")
        self.name_btn.clicked.connect(self.show_name_search)
        pl.addWidget(self.name_btn)
        self.help_btn = QToolButton()
        self.help_btn.setText("Ayuda")
        self.help_btn.setToolTip("Ayuda de búsqueda (F1)")
        self.help_btn.clicked.connect(self.show_help)
        pl.addWidget(self.help_btn)
        self.adv_btn = QToolButton()
        self.adv_btn.setText("Avanzada")
        self.adv_btn.setToolTip("Búsqueda avanzada")
        self.adv_btn.clicked.connect(self.show_advanced)
        pl.addWidget(self.adv_btn)
        lay.addWidget(self.pbox)
        self.prompt.installEventFilter(self)

        # --- filtros entendidos
        self.flags = QLabel()
        self.flags.setTextFormat(Qt.TextFormat.RichText)
        self.flags.setWordWrap(True)
        self.flags.setMinimumWidth(10)
        lay.addWidget(self.flags)

        # --- cabecera de resultados
        self.res_lab = QLabel()
        self.res_lab.setTextFormat(Qt.TextFormat.RichText)
        self.res_lab.setWordWrap(True)
        self.res_lab.setMinimumWidth(10)
        self.res_lab.linkActivated.connect(self._crumb)
        # recuento a la izquierda y herramientas a la derecha; en ventanas estrechas, una debajo de otra
        self.bar = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.bar.setSpacing(8)
        self.bar.addWidget(self.res_lab, 1)
        self.tools = QWidget()
        hb = QHBoxLayout(self.tools)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(4)
        self.aux_btn = self._tool("Auxiliares", "Mostrar ficheros auxiliares (THM, XML, XMP…)", checkable=True)
        self.aux_btn.setChecked(bool(state.settings["show_aux"]))
        self.aux_btn.toggled.connect(self._toggle_aux)
        hb.addWidget(self.aux_btn)
        self.save_btn = self._tool("Guardar", "Guardar esta búsqueda", icon="bookmark")
        self.save_btn.clicked.connect(self._save_search)
        hb.addWidget(self.save_btn)
        self.saved_btn = self._tool("Búsquedas", "Búsquedas guardadas", icon="down")
        self.saved_btn.clicked.connect(self._saved_menu)
        hb.addWidget(self.saved_btn)
        self.exp_btn = self._tool("Exportar", "Exportar resultados a CSV, Excel o PDF", icon="export")
        self.exp_btn.clicked.connect(self._export_menu)
        hb.addWidget(self.exp_btn)
        self.smaller = self._tool("", "Miniaturas más pequeñas", icon="minus")
        self.smaller.clicked.connect(lambda: self._zoom(-40))
        self.bigger = self._tool("", "Miniaturas más grandes", icon="plus")
        self.bigger.clicked.connect(lambda: self._zoom(40))
        hb.addWidget(self.smaller)
        hb.addWidget(self.bigger)
        self.v_grid = self._tool("", "Vista de cuadrícula", checkable=True, icon="grid")
        self.v_list = self._tool("", "Vista de lista", checkable=True, icon="list")
        self.v_grid.clicked.connect(lambda: self.set_view("grid"))
        self.v_list.clicked.connect(lambda: self.set_view("list"))
        hb.addWidget(self.v_grid)
        hb.addWidget(self.v_list)
        self.bar.addWidget(self.tools, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addLayout(self.bar)

        # --- vistas
        self.model = ResultsModel(self.lib, self)
        self.grid = GridView()
        self.grid.set_thumb_width(int(state.settings["thumb_size"] or 200))
        self.grid.setModel(self.model)
        self.listv = ListView()
        self.listv.setModel(self.model)
        self.listv.sort_requested.connect(self._sort)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.grid)
        self.stack.addWidget(self.listv)
        lay.addWidget(self.stack, 1)
        for v in (self.grid, self.listv):
            v.selectionModel().selectionChanged.connect(lambda *_, v=v: self._sel_changed(v))
            v.activated_entry.connect(self._activate)
            v.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            v.customContextMenuRequested.connect(lambda pos, v=v: self._context(v, pos))
        self.set_view(state.settings["view"] or "grid")
        QShortcut(QKeySequence("Ctrl+L"), self, activated=lambda: (self.prompt.setFocus(), self.prompt.selectAll()))
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.show_name_search)
        QShortcut(QKeySequence("F1"), self, activated=self.show_help)
        QShortcut(QKeySequence("Backspace"), self.grid, activated=self.go_up)
        QShortcut(QKeySequence("Backspace"), self.listv, activated=self.go_up)
        state.files_changed.connect(self._files_changed)
        state.connected_changed.connect(self._conn_changed)
        state.catalog_changed.connect(self._refresh_vocab)
        self._conn_changed()
        self._refresh_vocab()
        self.basket_cb = None
        self.export_cb = None

    def resizeEvent(self, e):
        super().resizeEvent(e)
        narrow = self.width() < BAR_MIN_W
        self.bar.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)

    def _tool(self, text, tip, checkable=False, icon=None):
        b = QToolButton()
        b.setText(text)
        if icon:
            set_icon(b, icon)
            if text:
                b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setToolTip(tip)
        b.setCheckable(checkable)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        return b

    def eventFilter(self, obj, ev):
        if obj is self.prompt:
            if ev.type() == ev.Type.FocusIn:
                self.pbox.setProperty("focus", True)
                self.pbox.style().polish(self.pbox)
            elif ev.type() == ev.Type.FocusOut:
                self.pbox.setProperty("focus", False)
                self.pbox.style().polish(self.pbox)
        return super().eventFilter(obj, ev)

    def _refresh_vocab(self):
        words = [f for f, _, _ in Q.FLAG_HELP] + ["#" + t for t in self.lib.tag_names()]
        self.prompt.set_vocab(words)

    def _conn_changed(self):
        self.model.connected = set(self.state.connected)
        self.grid.viewport().update()
        self.listv.viewport().update()

    # ------------------------------------------------------------------ vistas
    def set_view(self, v):
        old = self.current_view()
        rows = self._rows_of(old) if old is not None and old.selectionModel() else []
        self.stack.setCurrentIndex(0 if v == "grid" else 1)
        self.v_grid.setChecked(v == "grid")
        self.v_list.setChecked(v == "list")
        self.smaller.setVisible(v == "grid")
        self.bigger.setVisible(v == "grid")
        if self.state.settings["view"] != v:
            self.state.settings["view"] = v
        new = self.current_view()
        sm = new.selectionModel()
        if rows and sm is not None:
            sm.clearSelection()
            for k, r in enumerate(rows):
                idx = self.model.index(r, 0)
                if not idx.isValid():
                    continue
                flag = (QItemSelectionModel.SelectionFlag.ClearAndSelect if k == 0
                        else QItemSelectionModel.SelectionFlag.Select)
                if new is self.listv:
                    flag |= QItemSelectionModel.SelectionFlag.Rows
                sm.select(idx, flag)

    def current_view(self):
        return self.grid if self.stack.currentIndex() == 0 else self.listv

    def _zoom(self, d):
        w = max(120, min(420, self.grid.thumb_w + d))
        self.grid.set_thumb_width(w)
        self.state.settings["thumb_size"] = w

    def _toggle_aux(self, on):
        self.state.settings["show_aux"] = on
        if self.mode == "explore":
            self.explore(self.folder_id)

    # ------------------------------------------------------------------ búsqueda
    def run_query(self, text: str):
        self.mode = "search"
        self.folder_id = None
        self.last_query = text
        self._pending_visual = None
        self._searched_folder = None
        if self.prompt.text().strip() != text:
            self.prompt.setText(text)
        full = (text + " " + self.scope).strip()
        q = Q.parse(full)
        self._search_gen += 1
        gen = self._search_gen
        if q.visual:
            self._visual_search(full, q, gen)
            return
        if q.words:
            self._text_and_visual(full, q, gen)
            return
        res = self.lib.search(full)
        self._show_results(res, full)

    def _text_and_visual(self, full, q, gen):
        res = self.lib.search(full)
        client = self.visual_client
        if client is None or not client.available():
            self._show_results(res, full)
            return
        self._show_results(res, full, pending=True)
        self._pending_visual = {"gen": gen, "kind": "text", "res": res, "full": full}

        def done(ids):
            if gen != self._search_gen:
                return
            self._pending_visual = None
            if not ids:
                self._header_single(len(res.ids), res)
                if not res.ids:
                    self._mascot("sin_resultados")
                return
            _, excluded, conditions, order = Q.decompose(full)
            resto = Q.compose("", excluded, conditions, order)
            vres = self.lib.search(resto, extra_ids=ids)
            res.query.errors.extend(vres.query.errors)
            seen = set(res.ids)
            visual_ids = [i for i in vres.ids if i not in seen]
            self._show_blocks(visual_ids, res, vres)

        client.query(" ".join(q.words), done)

    def _visual_search(self, full, q, gen):
        sk = S.current()
        if self.visual_client is None:
            self.res_lab.setText(f'<span style="color:{sk.hex("error-text")}">Búsqueda visual no disponible</span>')
            return
        wait = "" if self.visual_client.ready else " (la primera vez tarda un poco: cargando el modelo)"
        self.res_lab.setText(f'<span style="color:{sk.hex("text-secondary")}">Buscando por contenido visual…{wait}</span>')
        self._mascot("buscando")
        self._pending_visual = {"gen": gen, "kind": "visual", "full": full}

        def done(ids):
            if gen != self._search_gen:
                return
            self._pending_visual = None
            res = self.lib.search(full.replace(f'--parece "{q.visual}"', "").replace(f"--parece {q.visual}", ""),
                                  extra_ids=ids)
            res.query = Q.parse(full)
            if not ids:
                res.query.errors.append("no hay huellas visuales todavía (lanza 'búsqueda visual' en la ficha del disco)")
            self._show_results(res, full)

        self.visual_client.query(q.visual, done)

    def visual_failed(self, msg: str):
        """El servidor visual falló: la búsqueda en curso deja de aparecer como «buscando»."""
        pending = self._pending_visual
        if pending is None:
            return
        self._pending_visual = None
        if pending["gen"] != self._search_gen:
            return
        if pending["kind"] == "text":
            res = pending["res"]
            if msg and msg not in res.query.errors:
                res.query.errors.append(msg)
            self._set_flags(res)
            self._header_single(len(res.ids), res)
            if not res.ids and pending["full"].strip():
                self._mascot("sin_resultados")
        else:
            q = Q.parse(pending["full"])
            if msg and msg not in q.errors:
                q.errors.append(msg)
            res = SimpleNamespace(ids=[], query=q, elapsed=0.0, disks=0)
            self._show_results(res, pending["full"])

    def _mascot(self, event: str):
        if self.mascot is not None:
            self.mascot.event_(event)

    def _set_flags(self, res):
        sk = S.current()
        chips = []
        for k, v in res.query.describe():
            chips.append(f'<span style="color:{sk.hex("text-secondary")}">{html_escape(k)}:</span>'
                         f'<span style="color:{sk.hex("text")}">{html_escape(v)}</span>')
        if res.query.visual:
            chips.append(f'<span style="color:{sk.hex("text-secondary")}">parece:</span>'
                         f'<span style="color:{sk.hex("info-text")}">{html_escape(res.query.visual)}</span>')
        for e in res.query.errors:
            chips.append(f'<span style="color:{sk.hex("error-text")}">{html_escape(e)}</span>')
        sep = " &nbsp; "
        # sin condiciones no se repite «toda la biblioteca»: ya lo dice el panel izquierdo
        self.flags.setText(sep.join(chips))
        self.flags.setVisible(bool(chips))

    def _header_single(self, n, res):
        sk = S.current()
        if n == 0:
            self.res_lab.setText(f'<span style="color:{sk.hex("text-secondary")}">{html_escape(sk.msg("no_results"))}</span>')
        else:
            secs = f"{res.elapsed:.3f}".replace(".", ",")
            self.res_lab.setText(
                f'<span style="color:{sk.hex("text")}"><b>{fmt_int(n)}</b> resultado{"s" if n != 1 else ""}</span>'
                f'<span style="color:{sk.hex("text-secondary")}"> en <b>{res.disks}</b> disco{"s" if res.disks != 1 else ""} · {secs} s</span>')

    def _show_results(self, res, full, pending=False):
        sk = S.current()
        self.model.set_files(res.ids)
        self._set_flags(res)
        self._header_single(len(res.ids), res)
        if pending:
            self._mascot("buscando")
        elif not res.ids and full.strip():
            self._mascot("sin_resultados")
        if pending:
            wait = "" if (self.visual_client and getattr(self.visual_client, "ready", False)) else (
                " (la primera vez tarda un poco: cargando el modelo)")
            self.res_lab.setText(self.res_lab.text() +
                                 f'<span style="color:{sk.hex("text-secondary")}"> · buscando también por contenido visual…'
                                 f'{wait}</span>')
        self.selection_changed.emit(None)
        self.info.highlight = [w for w in res.query.words] + res.query.flags.get("--dice", [])
        self.current_view().scrollToTop()

    def _show_blocks(self, visual_ids, text_res, visual_res):
        sk = S.current()
        nt, nv = len(text_res.ids), len(visual_ids)
        self._set_flags(text_res)
        if nv == 0:
            self._header_single(nt, text_res)
            return
        entries = self.model.entries
        if nt and not (entries and entries[0][0] == "section"):
            self.model.insert_section(0, TEXT_BLOCK_TITLE, nt)
        self.model.append_block(VISUAL_BLOCK_TITLE, visual_ids)
        if nt:
            secs = f"{text_res.elapsed:.3f}".replace(".", ",")
            disks = text_res.disks
            self.res_lab.setText(
                f'<span style="color:{sk.hex("text")}"><b>{fmt_int(nt)}</b> {TEXT_BLOCK_TITLE} · '
                f'<b>{fmt_int(nv)}</b> {VISUAL_BLOCK_TITLE}</span>'
                f'<span style="color:{sk.hex("text-secondary")}"> en <b>{disks}</b> disco{"s" if disks != 1 else ""} · {secs} s</span>')
        else:
            secs = f"{visual_res.elapsed:.3f}".replace(".", ",")
            disks = visual_res.disks
            self.res_lab.setText(
                f'<span style="color:{sk.hex("text")}"><b>{fmt_int(nv)}</b> {VISUAL_BLOCK_TITLE}</span>'
                f'<span style="color:{sk.hex("text-secondary")}"> en <b>{disks}</b> disco{"s" if disks != 1 else ""} · {secs} s</span>')

    def _sort(self, order):
        if self.mode == "explore":
            return
        if self._searched_folder is not None:
            self.search_folder(self._searched_folder, order)
            return
        t = self.last_query
        q = Q.parse(t)
        import re
        t = re.sub(r"\s--orden\s+\S+", "", " " + t).strip()
        self.run_query((t + f" --orden {order}").strip())

    # ------------------------------------------------------------------ explorador
    def explore(self, folder_id: int | None, disk_id: int | None = None):
        sk = S.current()
        self._search_gen += 1
        self._pending_visual = None
        self._searched_folder = None
        if folder_id is None and disk_id is not None:
            r = self.lib.root_folder(disk_id)
            if r is None:
                self.mode = "explore"
                self.folder_id = None
                self.model.set_files([])
                self.res_lab.setText(f'<span style="color:{sk.hex("text-secondary")}">Disco sin escanear todavía</span>')
                self.flags.setText("")
                self.selection_changed.emit(None)
                return
            folder_id = r["id"]
        if folder_id is None:
            return
        self.mode = "explore"
        self.folder_id = folder_id
        chain = self.lib.folder_chain(folder_id)
        if not chain:
            return
        disk = self.lib.disk(chain[0]["disk_id"])
        subs = self.lib.subfolders(folder_id)
        files = self.lib.folder_files(folder_id, show_aux=self.aux_btn.isChecked())
        self.model.set_files(files, subs)
        crumbs = [f'<a href="f:{chain[0]["id"]}" style="color:{sk.hex("accent-text")}; text-decoration:none">'
                  f'{html_escape(disk["name"])}</a>']
        for f in chain[1:]:
            crumbs.append(f'<a href="f:{f["id"]}" style="color:{sk.hex("text")}; text-decoration:none">'
                          f'{html_escape(f["name"])}</a>')
        up = ""
        if len(chain) > 1:
            up = (f' &nbsp; <a href="f:{chain[-2]["id"]}" style="color:{sk.hex("text-secondary")}; text-decoration:none">'
                  f'Subir</a>')
        cur = chain[-1]
        self.res_lab.setText(
            f' <span style="color:{sk.hex("text-tertiary")}">/</span> '.join(crumbs) + up +
            f'<span style="color:{sk.hex("text-secondary")}">  ·  <b>{fmt_int(len(subs))}</b> carpetas · <b>{fmt_int(len(files))}</b> ficheros · '
            f'{fmt_size(cur["total_size"])}</span>')
        self.flags.setText(f'<span style="color:{sk.hex("text-secondary")}">Se explora sin conectar el disco · '
                           f'Retroceso sube · doble clic entra</span>')
        self.selection_changed.emit(("folder", cur))
        self.current_view().scrollToTop()

    def go_up(self):
        if self.mode != "explore" or self.folder_id is None:
            return
        f = self.lib.folder(self.folder_id)
        if f and f["parent_id"]:
            self.explore(f["parent_id"])

    def _crumb(self, href):
        if href.startswith("f:"):
            self.explore(int(href[2:]))

    def _activate(self, row):
        e = self.model.entry(row)
        if not e or e[0] not in ("file", "folder"):
            return
        if e[0] == "folder":
            self.explore(e[1]["id"])
        else:
            r = self.model.file_row(row)
            if r and not self.state.open_file(r):
                if self.state.source_root(r["disk_id"]) is not None:
                    self.window().toast(f"«{r['name']}» ya no está en su sitio: puede que se haya movido o renombrado.")
                else:
                    self.window().toast(f"{r['disk_name']} no está conectado. Pínchalo para reproducir el clip.")

    # ------------------------------------------------------------------ selección
    def _rows_of(self, view):
        sm = view.selectionModel()
        if sm is None:
            return []
        # Por tramos: `selectedRows` sale vacío en la cuadrícula, que solo selecciona la primera columna.
        return sorted({r for span in sm.selection() for r in range(span.top(), span.bottom() + 1)})

    def selected_rows(self):
        return self._rows_of(self.current_view())

    def _file_ids_for(self, rows):
        out = []
        for r in rows:
            e = self.model.entry(r)
            if e and e[0] == "file":
                out.append(e[1])
        return out

    def selected_file_ids(self):
        return self._file_ids_for(self.selected_rows())

    def _sel_changed(self, v):
        if v is not self.current_view():
            return
        rows = self._rows_of(v)
        if not rows:
            return
        if len(rows) == 1:
            e = self.model.entry(rows[0])
            if e[0] == "folder":
                self.selection_changed.emit(("folder", e[1]))
            else:
                r = self.model.file_row(rows[0])
                if r is not None:
                    self.selection_changed.emit(("file", r))
        else:
            ids = self._file_ids_for(rows)
            if ids:
                self.selection_changed.emit(("multi", ids))

    def _files_changed(self, ids):
        self.model.refresh_rows(ids or None)

    def _folder_file_ids(self, folder_id):
        con = getattr(self.lib, "con", None)
        if con is not None:
            rows = con.execute(
                "WITH RECURSIVE tree(id) AS (SELECT ? UNION ALL "
                "SELECT f.id FROM folders f JOIN tree t ON f.parent_id=t.id) "
                "SELECT id FROM files WHERE folder_id IN (SELECT id FROM tree)", (folder_id,))
            return {r[0] for r in rows}
        ids = set()
        stack = [folder_id]
        while stack:
            fid = stack.pop()
            stack.extend(f["id"] for f in self.lib.subfolders(fid))
            ids.update(self.lib.folder_files(fid, show_aux=True))
        return ids

    def rerun(self):
        """Repite la búsqueda en pantalla cuando cambia el catálogo."""
        if self._searched_folder is not None:
            self.search_folder(self._searched_folder, self._folder_order)
        else:
            self.run_query(self.prompt.text().strip() if self.mode == "search" else "")

    def search_folder(self, folder, order=""):
        """Busca todos los ficheros de una carpeta y sus descendientes, por id y no por nombre."""
        self.mode = "search"
        self.folder_id = None
        self.last_query = ""
        self._pending_visual = None
        self._searched_folder, self._folder_order = folder, order
        self._search_gen += 1
        if self.prompt.text().strip():
            self.prompt.setText("")
        t0 = time.perf_counter()
        text = " ".join(p for p in ("--tipo todo", self.scope, order and f"--orden {order}") if p)
        res = self.lib.search(text)
        allowed = self._folder_file_ids(folder["id"])
        res.ids = [i for i in res.ids if i in allowed]
        res.disks = 1 if res.ids else 0
        res.elapsed = time.perf_counter() - t0
        self._show_results(res, "")
        self.flags.setText(f'<span style="color:{S.current().hex("text-secondary")}">'
                           f'Todo lo de la carpeta «{html_escape(folder["name"] or "raíz")}»</span>')

    # ------------------------------------------------------------------ menú contextual
    def _context(self, v, pos):
        idx = v.indexAt(pos)
        if not idx.isValid():
            return
        e = self.model.entry(idx.row())
        if not e or e[0] not in ("file", "folder"):
            return
        if not v.selectionModel().isSelected(idx):
            v.selectionModel().select(idx, QItemSelectionModel.SelectionFlag.ClearAndSelect |
                                      QItemSelectionModel.SelectionFlag.Rows)
        m = QMenu(self)
        if e[0] == "folder":
            f = e[1]
            m.addAction("Explorar", lambda: self.explore(f["id"]))
            if self.state.source_root(f["disk_id"]) is not None:
                m.addAction("Abrir en Windows", lambda: self.state.reveal(folder_row=f))
            m.addAction("Buscar todo lo de esta carpeta", lambda: self.search_folder(f))
            m.exec(v.viewport().mapToGlobal(pos))
            return
        ids = self.selected_file_ids()
        r = self.model.file_row(idx.row())
        on = self.state.source_root(r["disk_id"]) is not None
        a = m.addAction("Reproducir / abrir", lambda: self.state.open_file(r))
        a.setEnabled(on)
        a = m.addAction("Mostrar en carpeta de Windows", lambda: self.state.reveal(row=r))
        a.setEnabled(on)
        m.addAction("Explorar carpeta contenedora", lambda: self.explore(r["folder_id"]))
        m.addSeparator()
        bm = m.addMenu("Añadir a cesta")
        for b in self.lib.baskets():
            bm.addAction(f"{b['name']} ({b['n']})", lambda bid=b["id"]: self._to_basket(bid, ids))
        bm.addSeparator()
        bm.addAction("Nueva cesta…", lambda: self._to_basket(None, ids))
        rm = m.addMenu("Valorar")
        for s in range(0, 6):
            rm.addAction(f"{s} de 5" if s else "Sin valorar", lambda s=s: self._rate(ids, s))
        m.addAction("Etiquetar…", lambda: self.info._add_tag())
        m.addSeparator()
        m.addAction(f"Copiar ruta{'s' if len(ids) > 1 else ''}", lambda: self._copy_paths(ids))
        if r["kind"] in ("video", "audio"):
            m.addAction("Transcribir con Whisper", lambda: self.window().transcribe(r["disk_id"], ids))
        m.exec(v.viewport().mapToGlobal(pos))

    def _to_basket(self, bid, ids):
        if bid is None:
            name, ok = QInputDialog.getText(self, "Nueva cesta", "Nombre de la cesta (p. ej. el proyecto):")
            if not ok or not name.strip():
                return
            bid = self.lib.add_basket(name)
        self.lib.basket_add(bid, ids)
        self.window().toast(f"{len(ids)} elemento(s) añadidos a la cesta.")
        self.window().baskets_changed()

    def _rate(self, ids, s):
        if len(ids) > 1:
            what = (f"¿Quitar la valoración a {len(ids)} clips?" if not s else
                    f"¿Valorar {len(ids)} clips con {s} de 5?")
            if QMessageBox.question(self, "Valorar", what) != QMessageBox.StandardButton.Yes:
                return
        self.lib.set_rating(ids, s)
        self.state.files_changed.emit(ids)
        self.info.refresh()

    def _copy_paths(self, ids):
        from PySide6.QtGui import QGuiApplication
        rows = self.lib.rows(ids)
        lines = []
        for i in ids:
            r = rows.get(i)
            if r:
                root = self.state.source_root(r["disk_id"])
                lines.append((root + r["path"]) if root else (r["disk_name"] + "\\" + r["path"]))
        QGuiApplication.clipboard().setText("\n".join(lines))

    # ------------------------------------------------------------------ búsquedas guardadas / exportar
    def _save_search(self):
        if not self.last_query:
            self.window().toast("Escribe una búsqueda primero.")
            return
        name, ok = QInputDialog.getText(self, "Guardar búsqueda", "Nombre:", text=self.last_query[:40])
        if ok and name.strip():
            self.lib.save_search(name.strip(), self.last_query)
            self.window().toast("Búsqueda guardada.")

    def _saved_menu(self):
        m = QMenu(self)
        saved = self.lib.saved()
        if not saved:
            a = m.addAction("(no hay búsquedas guardadas)")
            a.setEnabled(False)
        for s in saved:
            sub = m.addMenu(s["name"])
            sub.addAction("Ejecutar", lambda q=s["query"]: self.run_query(q))
            sub.addAction("Borrar", lambda sid=s["id"]: self.lib.delete_saved(sid))
        hist = list(reversed(self.prompt.hist[-12:]))
        if hist:
            m.addSeparator()
            h = m.addMenu("Historial")
            for t in hist:
                h.addAction(t, lambda t=t: self.run_query(t))
        m.exec(self.saved_btn.mapToGlobal(self.saved_btn.rect().bottomLeft()))

    def _export_menu(self):
        selected = self.selected_file_ids()
        ids = selected or self.model.file_ids()
        m = QMenu(self)
        lab = f"{len(ids)} elementos ({'selección' if selected else 'todos los resultados'})"
        a = m.addAction(lab)
        a.setEnabled(False)
        m.addAction("CSV (Excel, Numbers…)", lambda: self.export_cb and self.export_cb("csv", ids))
        m.addAction("Excel con miniaturas (.xlsx)", lambda: self.export_cb and self.export_cb("xlsx", ids))
        m.addAction("PDF con miniaturas", lambda: self.export_cb and self.export_cb("pdf", ids))
        m.exec(self.exp_btn.mapToGlobal(self.exp_btn.rect().bottomLeft()))

    # ------------------------------------------------------------------ ayuda
    def show_name_search(self):
        NameSearchDialog(self.state, self).exec()

    def show_advanced(self):
        dlg = AdvancedSearchDialog(self.lib, self.prompt.text(), self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.prompt.setText(dlg.query_text())
            self.prompt._submit()

    def show_help(self):
        sk = S.current()
        rows = "".join(
            f'<tr><td style="color:{sk.hex("accent-text")}; padding-right:14px">{html_escape(f)}</td>'
            f'<td style="color:{sk.hex("text")}; padding-right:14px">{html_escape(ex)}</td>'
            f'<td style="color:{sk.hex("text-secondary")}">{html_escape(d)}</td></tr>' for f, ex, d in Q.FLAG_HELP)
        txt = (f'<p style="color:{sk.hex("text")}">Escribe palabras para buscar en nombres de ficheros y carpetas '
               f'(sin importar acentos ni mayúsculas). Añade opciones para filtrar:</p>'
               f'<table cellspacing="0" cellpadding="3">{rows}</table>'
               f'<p style="color:{sk.hex("text-secondary")}">Además: <span style="color:{sk.hex("accent-text")}">"frase exacta"</span> · '
               f'<span style="color:{sk.hex("accent-text")}">-palabra</span> excluye · '
               f'<span style="color:{sk.hex("accent-text")}">#etiqueta</span> · flechas arriba y abajo: historial · Esc limpia · '
               f'Ctrl+L va al campo de búsqueda.</p>'
               f'<p style="color:{sk.hex("text-secondary")}">Ejemplos:<br>'
               f'<span style="color:{sk.hex("text")}">rodea congreso --cam canon --dur &gt;30s</span><br>'
               f'<span style="color:{sk.hex("text")}">--fecha 2021-01 --tipo foto</span><br>'
               f'<span style="color:{sk.hex("text")}">#entrevista --dice "vivienda"</span><br>'
               f'<span style="color:{sk.hex("text")}">--parece "multitud con banderas de noche"</span></p>')
        box = QMessageBox(self)
        box.setWindowTitle("Ayuda de búsqueda")
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(txt)
        box.exec()
