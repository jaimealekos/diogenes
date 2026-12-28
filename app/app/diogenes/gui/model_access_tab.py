"""Pestaña «Modelos (MCP)» de Preferencias: qué ven los modelos, búsqueda por significado y conexión."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
                               QLineEdit, QProgressBar, QScrollArea, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from ..core import passages
from ..core.model_access import DATA_KINDS, Access, Resolution, access_section_readable, load_access
from ..core.util import fmt_int
from ..modelserver import connect
from . import skin as S
from .common import button, head, label
from .folder_checks import FolderChecks

ROLE_FOLDERS = Qt.ItemDataRole.UserRole          # carpetas sobre las que actúa la casilla de la fila
ROLE_INFO = Qt.ItemDataRole.UserRole + 1         # carpeta de la que informa una fila sin casilla
CHECK_ZONE = 24          # ancho en el que un clic cuenta como clic en la casilla
TREE_MIN_H = 240
FILTER_DELAY_MS = 150
COPIED_MS = 6000
LIVE_STATES = ("en cola", "activo", "pausado")
PREPARE_KINDS = ("componentes", "passages")
CHECKS = {"all": Qt.CheckState.Checked, "some": Qt.CheckState.PartiallyChecked, "none": Qt.CheckState.Unchecked}
DATA_LABELS = {
    "speech": "Transcripciones",
    "technical": "Datos técnicos (cámara, resolución, códec, código de tiempo, copias)",
    "images": "Imágenes (miniaturas y fotogramas)",
    "marks": "Etiquetas, notas, valoraciones y cestas",
}
DATA_GRID = {"speech": (0, 0), "technical": (0, 1), "images": (1, 0), "marks": (1, 1)}


def summary_text(enabled: bool, r: Resolution) -> str:
    disks = f"{r.disks_out} de {r.disks_total} discos"
    if not r.files_out:
        return "No sale ningún fichero" if enabled else "Con el permiso no saldría ningún fichero"
    if not enabled:
        return f"Con el permiso saldrían {fmt_int(r.files_out)} de {fmt_int(r.files_total)} ficheros · {disks}"
    if r.files_out == r.files_total:
        return f"Salen los {fmt_int(r.files_total)} ficheros · {disks}"
    return f"Salen {fmt_int(r.files_out)} de {fmt_int(r.files_total)} ficheros · {disks}"


def count_text(allowed: int, total: int) -> str:
    if not total:
        return "—"
    if allowed == total:
        return f"Todos ({fmt_int(total)})"
    return f"{fmt_int(allowed)} de {fmt_int(total)}" if allowed else f"Ninguno de {fmt_int(total)}"


def lost_text(lost) -> str:
    if len(lost) > 1:
        return (f"{len(lost)} carpetas con regla propia ya no están en el catálogo. "
                "Si les has cambiado el nombre, revisa las nuevas.")
    rule = lost[0]
    if rule.allowed:
        return (f"La carpeta «{rule.path}» del disco «{rule.disk_name}» salía y ya no está en el catálogo. "
                "Si le has cambiado el nombre, búscala con el nuevo y márcala; después, olvida la regla.")
    return (f"La carpeta «{rule.path}» del disco «{rule.disk_name}» no salía y ya no está en el catálogo. "
            "Por seguridad, no sale nada de la carpeta que la contenía. Si le has cambiado el nombre, "
            "búscala con el nuevo y desmárcala; después, olvida la regla.")


class FilterEdit(QLineEdit):
    """Campo del filtro: Intro o flecha abajo pasan al árbol; Escape con texto lo borra."""
    accepted = Signal()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.text():
            self.clear()
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Down):
            self.accepted.emit()
        else:
            super().keyPressEvent(e)


class AccessTree(QTreeWidget):
    """Árbol de casillas: el clic en la casilla o Espacio marcan; el nombre solo elige la fila."""
    toggled = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("AccessTree")
        self.setAccessibleName("Material que sale, por discos y carpetas")
        self.setColumnCount(2)
        self.setHeaderHidden(True)
        self.setUniformRowHeights(True)
        self.setMinimumHeight(TREE_MIN_H)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)

    def mousePressEvent(self, e):
        super().mousePressEvent(e)
        pos = e.position().toPoint()
        item = self.itemAt(pos)
        if item and e.button() == Qt.MouseButton.LeftButton and self.columnAt(pos.x()) == 0 \
                and 0 <= pos.x() - self.visualItemRect(item).left() < CHECK_ZONE:
            self.toggled.emit(item)

    def keyPressEvent(self, e):
        item = self.currentItem()
        if item and e.key() == Qt.Key.Key_Space:
            self.toggled.emit(item)
        elif item and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            item.setExpanded(not item.isExpanded())
        else:
            super().keyPressEvent(e)


class ModelAccessTab(QScrollArea):
    summary_changed = Signal(str)

    def __init__(self, state, jobs, parent=None):
        super().__init__(parent)
        self.state = state
        self.jobs = jobs
        saved = load_access()
        raw_section = state.settings.data.get("mcp")
        self._damaged = not access_section_readable(raw_section)
        self._damaged_raw = raw_section
        self._changed = False
        self.checks = FolderChecks(state.lib.con, saved)
        self._matches: list[int] | None = None        # None: sin filtro
        self._expanded: set[int] = set()              # desplegados antes de filtrar
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        self.setWidget(page)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 12, 8, 0)
        lay.setSpacing(12)
        self.damaged = label(
            "No se pudieron leer los permisos guardados para los modelos; por seguridad, "
            "los modelos no ven nada. Si cambias algo aquí y guardas, se sustituirán.",
            "Note", wrap=True)
        self.damaged.setVisible(self._damaged)
        lay.addWidget(self.damaged)
        self._build_permission(lay, saved)
        self.body = QWidget()
        lay.addWidget(self.body, 1)
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(12)
        self._build_data(body, saved)
        self._build_material(body, saved)
        bottom = QHBoxLayout()
        bottom.setSpacing(24)
        self._build_meaning(bottom)
        self._build_connect(bottom)
        body.addLayout(bottom)
        self.master.toggled.connect(self._permission_changed)
        self.baskets.toggled.connect(self._permission_changed)
        self.data["speech"].toggled.connect(lambda *_: self._show_index())
        jobs.changed.connect(self._jobs_changed)
        jobs.finished.connect(self._jobs_changed)
        self._read_index()
        self._fill_tree()
        self._permission_changed()
        self.master.toggled.connect(self._mark_changed)
        self.baskets.toggled.connect(self._mark_changed)
        for box in self.data.values():
            box.toggled.connect(self._mark_changed)
        self.new_disks.toggled.connect(self._mark_changed)

    # ------------------------------------------------------------------ construcción
    def _build_permission(self, lay, saved: Access):
        row = QHBoxLayout()
        row.setSpacing(24)
        self.master = QCheckBox("Permitir que los modelos consulten el catálogo")
        self.master.setChecked(saved.enabled)
        self.baskets = QCheckBox("Y que creen cestas")
        self.baskets.setChecked(saved.baskets)
        self.baskets.setAccessibleName("Permitir que los modelos creen cestas")
        self.baskets.setToolTip("Solo añaden: no borran nada. Si cambias una cesta suya, pasa a ser tuya.")
        row.addWidget(self.master)
        row.addWidget(self.baskets)
        row.addStretch(1)
        block = QVBoxLayout()
        block.setSpacing(4)
        block.addLayout(row)
        self.permission_note = label(obj="Note", wrap=True)
        block.addWidget(self.permission_note)
        lay.addLayout(block)

    @staticmethod
    def _section(title: str, *widgets) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(head(title))
        row.addStretch(1)
        for w in widgets:
            row.addWidget(w)
        return row

    def _build_data(self, lay, saved: Access):
        mark = button("Marcar todo", obj="Small", cb=lambda: self._set_data(True))
        unmark = button("Desmarcar todo", obj="Small", cb=lambda: self._set_data(False))
        mark.setAccessibleName("Marcar todos los datos")
        unmark.setAccessibleName("Desmarcar todos los datos")
        self.data_buttons = (mark, unmark)
        block = QVBoxLayout()
        block.setSpacing(4)
        block.addLayout(self._section("Qué datos salen", mark, unmark))
        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(0)
        grid.setColumnStretch(1, 1)
        self.data: dict[str, QCheckBox] = {}
        for kind, (r, c) in DATA_GRID.items():
            box = QCheckBox(DATA_LABELS[kind])
            box.setChecked(kind in saved.data)
            self.data[kind] = box
            grid.addWidget(box, r, c)
        block.addLayout(grid)
        block.addWidget(label("Nombre, disco, ruta y fecha del material permitido salen siempre. "
                              "Lo desmarcado ni sale ni se puede buscar.", "Note", wrap=True))
        lay.addLayout(block)

    def _build_material(self, lay, saved: Access):
        self.mark = button("Marcar todo", obj="Small", cb=lambda: self._set_material(True))
        self.unmark = button("Desmarcar todo", obj="Small", cb=lambda: self._set_material(False))
        lay.addLayout(self._section("Qué material sale", self.mark, self.unmark))
        self.filter = FilterEdit()
        self.filter.setPlaceholderText("Filtrar carpetas por nombre…")
        self.filter.setClearButtonEnabled(True)
        self.filter.accepted.connect(self._go_to_match)
        self._filter_timer = QTimer(self, singleShot=True, interval=FILTER_DELAY_MS)
        self._filter_timer.timeout.connect(self._apply_filter)
        self.filter.textChanged.connect(lambda *_: self._filter_timer.start())
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self.filter.setFocus)
        lay.addWidget(self.filter)
        self.notice = QFrame()
        self.notice.setObjectName("Notice")
        nl = QHBoxLayout(self.notice)
        nl.setContentsMargins(12, 8, 8, 8)
        self.notice_text = label(wrap=True)
        self.forget = button("Olvidar la regla", obj="Small", cb=self._forget)
        nl.addWidget(self.notice_text, 1)
        nl.addWidget(self.forget)
        lay.addWidget(self.notice)
        self.empty = label(obj="Note", wrap=True)
        lay.addWidget(self.empty)
        self.tree = AccessTree()
        self.tree.toggled.connect(self._toggle)
        lay.addWidget(self.tree, 1)
        self.new_disks = QCheckBox("Incluir los discos que añada en el futuro")
        self.new_disks.setChecked(saved.new_disks)
        lay.addWidget(self.new_disks)

    def _build_meaning(self, lay):
        self.prepare = button("Preparar", obj="Small", cb=self._prepare)
        self.index_text = label(obj="Note", wrap=True)
        self.index_bar = QProgressBar()
        self.index_bar.setTextVisible(False)
        col = QVBoxLayout()
        col.setSpacing(4)
        col.addLayout(self._section("Búsqueda por significado", self.prepare))
        col.addWidget(self.index_text)
        col.addWidget(self.index_bar)
        col.addStretch(1)
        lay.addLayout(col, 1)

    def _build_connect(self, lay):
        self.copied = label(obj="Note", wrap=True)
        self._copied_timer = QTimer(self, singleShot=True, interval=COPIED_MS)
        self._copied_timer.timeout.connect(self.copied.clear)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(button("Orden para Claude Code", "copy", obj="Small", tip="Copia la orden que lo registra",
                             cb=lambda: self._copy(connect.claude_code_command(), "Orden copiada. Pégala en una terminal.")))
        row.addWidget(button("Configuración JSON", "copy", obj="Small", tip="Copia la configuración para otros programas",
                             cb=lambda: self._copy(connect.json_config(), "Configuración copiada. Pégala en el otro programa.")))
        col = QVBoxLayout()
        col.setSpacing(4)
        col.addLayout(self._section("Conectar"))
        col.addLayout(row)
        col.addWidget(self.copied)
        col.addStretch(1)
        lay.addLayout(col)

    # ------------------------------------------------------------------ árbol
    def _fill_tree(self):
        lib = self.state.lib
        self.items: dict[int, QTreeWidgetItem] = {}
        for c in lib.collections():
            disks = [(d, self.checks.roots[d["id"]]) for d in lib.disks(c["id"]) if d["id"] in self.checks.roots]
            if not disks:
                continue
            top = self._row(self.tree, c["name"], [root for _, root in disks])
            for d, root in disks:
                self._add_folder(top, root, d["name"])
                if not self.checks.identified(root):
                    self.items[root].setText(0, f"{d['name']} · sin identificar")
                    self.items[root].setToolTip(0, "No sale: Diogenes no pudo escribir su identificador en el disco. "
                                                   "Vuelve a añadirlo cuando admita escritura.")
            top.setExpanded(True)
        has_disks = bool(self.items)
        self.tree.setVisible(has_disks)
        self.filter.setEnabled(has_disks)

    @staticmethod
    def _row(parent, text: str, folders: list[int]) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent, [text, ""])
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setData(0, ROLE_FOLDERS, folders)
        return item

    def _add_folder(self, parent, fid: int, name: str):
        """Fila de una carpeta y, debajo, las de sus subcarpetas."""
        item = self.items[fid] = self._row(parent, name, [fid])
        children = self.checks.children.get(fid, ())
        for child in children:
            self._add_folder(item, child, self.checks.folders[child]["name"])
        if children:
            info = QTreeWidgetItem(item)
            info.setFlags(Qt.ItemFlag.ItemIsEnabled)
            info.setData(0, ROLE_INFO, fid)

    def _all_rows(self):
        stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while stack:
            item = stack.pop()
            yield item
            stack.extend(item.child(i) for i in range(item.childCount()))

    def _show_material(self):
        """Lleva al árbol, al aviso y al resumen el estado de las casillas."""
        secondary = QBrush(S.current().c("text-secondary" if self.master.isChecked() else "text-tertiary"))
        self.tree.setUpdatesEnabled(False)
        for item in self._all_rows():
            info = item.data(0, ROLE_INFO)
            if info is not None:
                self._show_info(item, info, secondary)
                continue
            folders = item.data(0, ROLE_FOLDERS)
            states = {self.checks.state(f) for f in folders}
            item.setCheckState(0, CHECKS[states.pop() if len(states) == 1 else "some"])
            counts = [self.checks.files(f) for f in folders]
            item.setText(1, count_text(sum(c[0] for c in counts), sum(c[1] for c in counts)))
            item.setForeground(1, secondary)
        self.tree.setUpdatesEnabled(True)
        lost = self.checks.resolution.lost
        self.notice.setVisible(bool(lost))
        if lost:
            self.notice_text.setText(lost_text(lost))
            self.forget.setText("Olvidar la regla" if len(lost) == 1 else f"Olvidar las {len(lost)} reglas")
            self.notice.setToolTip("\n".join(
                f"{r.disk_name} · {r.path} · {'salía' if r.allowed else 'no salía'}" for r in lost))
        self._show_summary()

    def _show_info(self, item, fid: int, brush: QBrush):
        """Qué pasa con los ficheros sueltos de una carpeta marcada a medias."""
        item.setHidden(self.checks.state(fid) != "some" or self._matches is not None)
        out = self.checks.allows(fid)
        n = self.checks.direct.get(fid, 0)
        if n:
            item.setText(0, f"{fmt_int(n)} ficheros sueltos y lo que llegue nuevo: {'salen' if out else 'no salen'}")
        else:
            item.setText(0, f"Lo que llegue nuevo: {'sale' if out else 'no sale'}")
        item.setForeground(0, brush)

    def _show_summary(self):
        self.summary = summary_text(self.master.isChecked(), self.checks.resolution)
        self.summary_changed.emit(self.summary)

    def _mark_changed(self, *_):
        self._changed = True

    def _toggle(self, item):
        folders = item.data(0, ROLE_FOLDERS)
        if folders is None or not self._can_toggle(item):
            return
        self.checks.set(folders, item.checkState(0) != Qt.CheckState.Checked)
        self._mark_changed()
        self._show_material()

    def _can_toggle(self, item) -> bool:
        """Con filtro solo se marcan las coincidencias y su contenido: el resto oculta carpetas."""
        if self._matches is None:
            return True
        matches = set(self._matches)
        while item is not None:
            folders = item.data(0, ROLE_FOLDERS)
            if len(folders) == 1 and folders[0] in matches:
                return True
            item = item.parent()
        return False

    def _set_material(self, allowed: bool):
        if self._matches is None:
            self.checks.set_all(allowed)
        else:
            self.checks.set(self._matches, allowed)
        self._mark_changed()
        self._show_material()

    def _forget(self):
        self.checks.forget_lost()
        self._mark_changed()
        self._show_material()

    # ------------------------------------------------------------------ filtro
    def _apply_filter(self):
        text = self.filter.text().strip()
        if self._matches is None:
            self._expanded = {id(i) for i in self._all_rows() if i.isExpanded()}
        was_filtered = self._matches is not None
        self._matches = self.checks.matches(text) if text else None
        self.tree.setUpdatesEnabled(False)
        if self._matches is None:
            if was_filtered:
                for item in self._all_rows():
                    item.setHidden(False)
                    item.setExpanded(id(item) in self._expanded)
        else:
            self._show_matches()
        self.tree.setUpdatesEnabled(True)
        self._show_scope()

    def _show_matches(self):
        for item in self._all_rows():
            item.setHidden(True)
            item.setExpanded(False)
        for fid in self._matches:
            self._unhide_below(self.items[fid])
            parent = self.items[fid].parent()
            while parent is not None:
                parent.setHidden(False)
                parent.setExpanded(True)
                parent = parent.parent()

    def _unhide_below(self, item):
        stack = [item]
        while stack:
            it = stack.pop()
            it.setHidden(False)
            stack.extend(it.child(i) for i in range(it.childCount()))

    def _show_scope(self):
        """Rótulos de los botones: con filtro dicen a cuántas carpetas afectan."""
        n = None if self._matches is None else len(self._matches)
        what = {None: "todo", 0: "las coincidencias", 1: "la coincidencia"}.get(n, f"las {n} coincidencias")
        for b, verb in ((self.mark, "Marcar"), (self.unmark, "Desmarcar")):
            b.setText(f"{verb} {what}")
            b.setAccessibleName(f"{verb} todo el material" if n is None else f"{verb} {what}")
            b.setEnabled(bool(self.items) and n != 0)
        if not self.items:
            self.empty.setText("Aún no hay discos. Añade el primero con «Añadir disco».")
        elif n == 0:
            self.empty.setText(f"Ninguna carpeta contiene «{self.filter.text().strip()}».")
        self.empty.setVisible(not self.items or n == 0)
        roles = ("text-secondary", "text") if self.master.isChecked() else ("text-tertiary", "text-tertiary")
        dim, normal = (QBrush(S.current().c(r)) for r in roles)
        for item in self._all_rows():
            if item.data(0, ROLE_FOLDERS) is not None and not item.isHidden():
                can = self._can_toggle(item)
                item.setForeground(0, normal if can else dim)
                item.setToolTip(0, item.text(0) if can else "Borra el filtro para marcar la carpeta entera.")
        self._show_material()

    def _go_to_match(self):
        """Del campo al árbol, sobre la primera coincidencia."""
        self._filter_timer.stop()
        self._apply_filter()
        if self._matches:
            self.tree.setCurrentItem(self.items[self._matches[0]])
        self.tree.setFocus()

    # ------------------------------------------------------------------ permiso y datos
    def _permission_changed(self, *_):
        on = self.master.isChecked()
        self.body.setEnabled(on)
        self.baskets.setEnabled(on)
        self._show_scope()
        if not on:
            note = "Apagado, los modelos no ven nada. Lo marcado abajo se conserva."
        elif self.baskets.isChecked():
            note = ("Encendido, los modelos ven solo lo marcado abajo. "
                    "Pueden crear cestas nuevas; las tuyas no las tocan.")
        else:
            note = "Encendido, los modelos ven solo lo marcado abajo."
        self.permission_note.setText(note)

    def _set_data(self, on: bool):
        for box in self.data.values():
            box.setChecked(on)
        self._mark_changed()

    def access(self) -> Access:
        """Lo marcado ahora, sin guardar."""
        values = {
            "enabled": self.master.isChecked(),
            "baskets": self.baskets.isChecked(),
            "data": frozenset(k for k in DATA_KINDS if self.data[k].isChecked()),
            "rules": self.checks.rules(),
            "new_disks": self.new_disks.isChecked(),
        }
        if self._damaged and not self._changed:
            return Access(**values, _keep_raw=self._damaged_raw)
        return Access(**values)

    # ------------------------------------------------------------------ búsqueda por significado
    def _prepare(self):
        self.jobs.prepare_passages()
        self._show_index()

    def _jobs_changed(self, job):
        if job is None or job.kind not in PREPARE_KINDS:
            return
        if job.state not in LIVE_STATES:
            self._read_index()
        else:
            self._show_index()

    def _read_index(self):
        self.index = passages.status(self.state.lib.con)
        self._show_index()

    def _prepare_job(self):
        """Trabajo que cuenta el estado: el que corre o espera; si no, el último de pasajes que falló."""
        jobs = [j for j in self.jobs.jobs if j.kind in PREPARE_KINDS]
        wanted = [j for j in jobs if j.kind == "passages" and j.state in LIVE_STATES]
        if wanted:
            running = [j for j in jobs if j.state in ("activo", "pausado")]
            return running[0] if running else wanted[0]
        last = next((j for j in reversed(jobs) if j.kind == "passages"), None)
        return last if last and last.state == "error" else None

    def _show_index(self):
        text, ready, frac = self._index_state(self._prepare_job())
        if not self.data["speech"].isChecked():
            text += "\nNecesita «Transcripciones» marcado."
        self.index_text.setText(text)
        self.prepare.setEnabled(ready)
        self.index_bar.setVisible(frac is not None)
        self.index_bar.setValue(int((frac or 0) * 100))

    def _index_state(self, job) -> tuple[str, bool, float | None]:
        """Texto, si se puede preparar y avance."""
        ix = self.index
        if job and job.state == "error":
            return f"No se pudo preparar: {job.message.rstrip('.')}. Vuelve a intentarlo.", True, None
        if job and job.state == "en cola":
            return "En espera de otro trabajo.", False, None
        if job:
            done = f"{fmt_int(job.done)} de {fmt_int(job.total)}"
            if job.state == "pausado":
                return f"En pausa en «Trabajos»: {done}.", False, job.frac
            if job.kind == "componentes":
                return f"Descargando el modelo: {int(job.frac * 100)} %…", False, job.frac
            return f"Preparando: {done}…", False, job.frac
        if not ix.transcripts:
            return "Aún no hay transcripciones.", False, None
        if not ix.model_ready:
            return "Falta el modelo de búsqueda; se descarga al preparar.", True, None
        if ix.pending == ix.transcripts:
            return f"Sin preparar: {fmt_int(ix.pending)} transcripciones por indexar.", True, None
        if ix.pending:
            return f"Faltan {fmt_int(ix.pending)} de {fmt_int(ix.transcripts)} transcripciones.", True, None
        return f"Al día: {fmt_int(ix.transcripts)} transcripciones.", False, None

    # ------------------------------------------------------------------ conexión
    def _copy(self, text: str, done: str):
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(text)
        if clipboard.text() != text:
            done = "No se pudo copiar. Vuelve a intentarlo."
        elif not load_access().enabled:
            done = "Copiada. Funcionará cuando guardes."
        self.copied.setText(done)
        self._copied_timer.start()
