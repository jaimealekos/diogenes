"""Panel de información del elemento seleccionado."""
from __future__ import annotations

import json
import re

from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
                               QCompleter)

from ..core.util import KIND_LABEL, fmt_date, fmt_dur, fmt_fps, fmt_int, fmt_size, iso_local, res_label
from . import skin as S
from .common import FlowLayout, button, head, html_escape, label, thumbs

ROW_PAD = 4      # espacio vertical (px) arriba y abajo de cada fila de la ficha
PANE_PAD = 20    # margen de la ficha por los cuatro lados
THUMB_PAD = 8    # alto extra de la miniatura grande para la tira de fotogramas
KEY_COL_W = 76   # ancho de la columna de rótulos


_ACC = {"a": "aáàä", "e": "eéèë", "i": "iíìï", "o": "oóòö", "u": "uúùü", "n": "nñ"}


def _accent_rx(word: str) -> str:
    from ..core.util import norm
    return "".join(f"[{_ACC[c]}]" if c in _ACC else re.escape(c) for c in norm(word))


def brk(t: str) -> str:
    """Permite cortar rutas largas tras cada barra."""
    return t.replace("\\", "\\​")


class BigThumb(QWidget):
    """Miniatura grande que se recorre con el ratón."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.fid = None
        self.n = 0
        self.frame = 0
        self.kind = ""
        self.setMouseTracking(True)
        self.setMinimumHeight(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        thumbs().loaded.connect(lambda f, i: self.update() if f == self.fid else None)

    def set_file(self, fid, n, kind):
        self.fid, self.n, self.kind, self.frame = fid, n, kind, 0
        for i in range(n):
            thumbs().get(fid, i)
        self.update()

    def mouseMoveEvent(self, e):
        if self.n > 1:
            f = min(self.n - 1, int(e.position().x() / max(1, self.width()) * self.n))
            if f != self.frame:
                self.frame = f
                self.update()

    def leaveEvent(self, e):
        self.frame = 0
        self.update()

    def paintEvent(self, e):
        sk = S.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRect(0, 0, self.width(), self.height() - 6)
        p.fillRect(r, sk.c("surface-2"))
        p.setPen(QPen(sk.c("rule"), 1))
        p.drawRect(r.adjusted(0, 0, -1, -1))
        pm = thumbs().get(self.fid, self.frame) if (self.fid and self.n) else None
        if pm is not None and not pm.isNull():
            s = pm.size().scaled(r.adjusted(2, 2, -2, -2).size(), Qt.AspectRatioMode.KeepAspectRatio)
            p.drawPixmap(QRect(r.left() + (r.width() - s.width()) // 2, r.top() + (r.height() - s.height()) // 2,
                               s.width(), s.height()), pm)
        else:
            p.setPen(sk.c("text-tertiary"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, "Sin miniatura" if self.fid else "")
        if self.n > 1:
            seg = (self.width() - (self.n - 1) * 2) / self.n
            for i in range(self.n):
                p.fillRect(QRect(int(i * (seg + 2)), self.height() - 3, int(seg), 2),
                           sk.c("accent-text") if i == self.frame else sk.c("text-tertiary"))
        p.end()


class Stars(QWidget):
    changed = Signal(int)

    def __init__(self):
        super().__init__()
        self.value = 0
        self.hover = -1
        self.setMouseTracking(True)
        self.setFixedHeight(22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Valoración (clic en la misma estrella para quitarla)")

    def set_value(self, v):
        self.value = v or 0
        self.update()

    def _star_at(self, x):
        return min(5, max(1, int(x // 20) + 1))

    def mouseMoveEvent(self, e):
        self.hover = self._star_at(e.position().x()) if e.position().x() < 100 else -1
        self.update()

    def leaveEvent(self, e):
        self.hover = -1
        self.update()

    def mousePressEvent(self, e):
        if e.position().x() >= 100:
            return
        s = self._star_at(e.position().x())
        self.value = 0 if s == self.value else s
        self.changed.emit(self.value)
        self.update()

    def paintEvent(self, e):
        sk = S.current()
        p = QPainter(self)
        show = self.hover if self.hover > 0 else self.value
        for i in range(5):
            color = sk.hex("accent-text") if i < show else sk.hex("text-tertiary")
            p.drawPixmap(QRect(i * 20 + 2, 3, 16, 16), sk.pixmap("star", color, 16))
        p.end()


class TagBar(QWidget):
    tag_clicked = Signal(str)
    add_requested = Signal()
    remove_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.lab = QLabel()
        self.lab.setTextFormat(Qt.TextFormat.RichText)
        self.lab.setWordWrap(True)
        self.lab.linkActivated.connect(self._link)
        self.lab.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.lab)
        self.tags: list[str] = []

    def set_tags(self, tags):
        sk = S.current()
        self.tags = tags
        parts = [f'<a href="t:{html_escape(t)}" style="color:{sk.hex("accent-text")}; text-decoration:none">#{html_escape(t)}</a>'
                 for t in tags]
        parts.append(f'<a href="add" style="color:{sk.hex("text-secondary")}; text-decoration:none">Añadir etiqueta</a>')
        if tags:
            parts.append(f'<a href="del" style="color:{sk.hex("text-tertiary")}; text-decoration:none">Quitar</a>')
        self.lab.setText("&nbsp; ".join(parts))

    def _link(self, href):
        if href == "add":
            self.add_requested.emit()
        elif href == "del":
            m = QMenu(self)
            for t in self.tags:
                m.addAction(f"Quitar #{t}", lambda t=t: self.remove_requested.emit(t))
            m.exec(self.cursor().pos())
        elif href.startswith("t:"):
            self.tag_clicked.emit(href[2:])


class InfoPanel(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.lib = state.lib
        self.setObjectName("InfoPane")
        self.cur = None          # ("file", row) | ("folder", row) | ("multi", ids)
        self.highlight: list[str] = []
        self._notes_target = None      # ("file"|"folder", id) al que pertenece la nota en curso
        self._notes_dirty = False
        self._preserve_notes = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        self.body = QWidget()
        self.body.setObjectName("Pane")
        self.body.setMinimumWidth(10)
        self.scroll.setWidget(self.body)
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(PANE_PAD, PANE_PAD, PANE_PAD, PANE_PAD)
        self.lay.setSpacing(12)
        self.title = head("Selección")
        self.title.setTextFormat(Qt.TextFormat.RichText)
        self.title.setWordWrap(True)
        self.lay.addWidget(self.title)
        self.big = BigThumb()
        self.lay.addWidget(self.big)
        self.kv = QLabel()
        self.kv.setTextFormat(Qt.TextFormat.RichText)
        self.kv.setWordWrap(True)
        self.kv.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                        Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.kv.linkActivated.connect(self._kv_link)
        self.kv.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.kv.setMinimumWidth(10)
        self.lay.addWidget(self.kv)
        self.tags = TagBar()
        self.tags.tag_clicked.connect(lambda t: self.state.search_requested.emit(f"#{t}"))
        self.tags.add_requested.connect(self._add_tag)
        self.tags.remove_requested.connect(self._remove_tag)
        self.lay.addWidget(self.tags)
        self.stars = Stars()
        self.stars.changed.connect(self._rate)
        self.lay.addWidget(self.stars)
        self.notes_head = label("Notas", "Block")
        self.lay.addWidget(self.notes_head)
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Escribe aquí lo que recuerdes de este material…")
        self.notes.setFixedHeight(70)
        self._notes_timer = QTimer(self)
        self._notes_timer.setSingleShot(True)
        self._notes_timer.timeout.connect(self.flush_notes)
        self.notes.textChanged.connect(self._notes_changed)
        self.lay.addWidget(self.notes)
        self.tr_head = label("Transcripción", "Block")
        self.lay.addWidget(self.tr_head)
        self.tr = QLabel()
        self.tr.setTextFormat(Qt.TextFormat.RichText)
        self.tr.setWordWrap(True)
        self.tr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.tr.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lay.addWidget(self.tr)
        self.actions = QWidget()
        self.act_lay = FlowLayout(self.actions)
        # lo que se hace con el clip va arriba, bajo la imagen: al final quedaba tras la transcripción
        self.lay.insertWidget(2, self.actions)
        self.lay.addStretch(1)
        self.basket_cb = None
        self.transcribe_cb = None
        self.show_empty()
        state.connected_changed.connect(self.refresh)

    # ------------------------------------------------------------------
    def resizeEvent(self, e):
        # El alto sale del ancho de la ficha y no del de la miniatura: si dependiera del hueco que deja
        # la barra de desplazamiento, ponerla y quitarla se provocarían una a otra sin fin.
        self.big.setFixedHeight((self.width() - 2 * PANE_PAD) * 9 // 16 + THUMB_PAD)
        super().resizeEvent(e)

    def _clear_actions(self):
        while self.act_lay.count():
            w = self.act_lay.takeAt(0).widget()
            if w:
                w.deleteLater()

    def _add_action(self, text, icon, cb, enabled=True, tip=""):
        b = button(text, icon, "Small", cb=cb, tip=tip)
        b.setEnabled(enabled)
        self.act_lay.addWidget(b)
        self.actions.updateGeometry()
        return b

    def _set_title(self, inner_html: str):
        """Nombre de lo seleccionado, como título de la ficha."""
        self.title.setText(inner_html)

    def show_empty(self):
        self.cur = None
        sk = S.current()
        self._set_title("Nada seleccionado")
        self.big.set_file(None, 0, "")
        self.big.hide()
        self.kv.setText(f'<p style="color:{sk.hex("text-secondary")}">Selecciona un clip para ver sus datos.<br>'
                        f'Pasa el ratón por encima de una miniatura para recorrer el clip.</p>')
        for w in (self.tags, self.stars, self.notes, self.notes_head, self.tr, self.tr_head):
            w.hide()
        self._clear_actions()

    def refresh(self):
        if self.cur is None:
            return
        keep_notes = self.notes.hasFocus() or self._notes_dirty
        self.flush_notes()
        kind, obj = self.cur
        self._preserve_notes = keep_notes
        try:
            if kind == "file":
                r = self.lib.file(obj["id"])
                if r:
                    self.show_file(r)
            elif kind == "folder":
                r = self.lib.folder(obj["id"])
                if r:
                    self.show_folder(r)
            elif kind == "multi":
                self.show_multi(obj)
        finally:
            self._preserve_notes = False

    def _kv(self, rows):
        sk = S.current()
        h = '<table cellspacing="0" cellpadding="0" width="100%">'
        for k, v in rows:
            if v is None or v == "":
                continue
            h += (f'<tr><td style="color:{sk.hex("text-secondary")}; padding:{ROW_PAD}px 10px {ROW_PAD}px 0" valign="top" '
                  f'width="{KEY_COL_W}">{k[0].upper()}{k[1:]}</td>'
                  f'<td style="color:{sk.hex("text")}; padding:{ROW_PAD}px 0">{v}</td></tr>')
        return h + "</table>"

    def show_file(self, r):
        self.flush_notes()
        fresh = self.lib.file(r["id"])
        if fresh is not None:
            r = fresh
        sk = S.current()
        self.cur = ("file", r)
        self._notes_target = ("file", r["id"])
        self._notes_dirty = False
        name = html_escape(r["name"])
        self._set_title(name)
        self.big.show()
        self.big.set_file(r["id"], r["nthumbs"] or 0, r["kind"])
        letter = self.state.letter(r["disk_id"])
        on = letter is not None
        root = self.state.source_root(r["disk_id"])
        dim = sk.hex("text-secondary")
        if on:
            disk_txt = (f'{html_escape(r["disk_name"])} <span style="color:{sk.hex("accent-text")}">'
                        f'conectado en {letter}</span>')
        elif self.state.via_backup(r["disk_id"]):
            disk_txt = (f'{html_escape(r["disk_name"])} <span style="color:{sk.hex("accent-text")}">'
                        f'desde su copia en {root[:2]}</span>')
        else:
            disk_txt = (f'{html_escape(r["disk_name"])} <span style="color:{sk.hex("text-tertiary")}">'
                        f'desconectado</span>')
        folder = r["path"].rsplit("\\", 1)[0] if "\\" in r["path"] else ""
        src_txt = {"cámara": "metadatos de cámara", "meta": "metadatos", "exif": "EXIF", "bwf": "grabadora",
                   "carpeta": "nombre de carpeta", "mtime": "fecha del fichero"}.get(r["shoot_src"] or "", "")
        img = None
        if r["width"]:
            parts = [f'<span style="color:{sk.hex("text")}">{res_label(r["width"], r["height"])}</span> '
                     f'{r["width"]}×{r["height"]}']
            if r["fps"]:
                parts.append(fmt_fps(r["fps"], bool(r["interlaced"])))
            if r["vcodec"]:
                parts.append(r["vcodec"])
            img = " · ".join(parts)
        extra = {}
        try:
            extra = json.loads(r["extra"] or "{}")
        except Exception:
            pass
        if extra.get("perfil") and img:
            img += f' <span style="color:{dim}">({html_escape(str(extra["perfil"]))})</span>'
        audio = None
        if r["acodec"]:
            audio = f'{r["acodec"]} · {r["achannels"] or "?"} ch'
            if r["asr"]:
                audio += f' · {r["asr"] / 1000:g} kHz'.replace(".", ",")
            if extra.get("bits"):
                audio += f' · {extra["bits"]} bit'
        dur = None
        if r["duration"]:
            dur = fmt_dur(r["duration"])
            if r["timecode"]:
                dur += f' <span style="color:{dim}">tc {html_escape(r["timecode"])}</span>'
        sides = self.lib.sidecars(r["id"])
        side_txt = ", ".join(html_escape(s["name"]) for s in sides[:6]) if sides else None
        rec_extra = []
        for k in ("descripcion", "escena", "toma", "nota", "proyecto"):
            if extra.get(k):
                rec_extra.append((k, html_escape(str(extra[k]))))
        rows = [
            ("disco", disk_txt),
            ("carpeta", f'<a href="folder" style="color:{sk.hex("info-text")}; text-decoration:none">'
                        f'{brk(html_escape(folder)) or "/"}</a>'),
            ("rodaje", f'{fmt_date(r["shoot_date"], True)} <span style="color:{dim}"><br>según {src_txt}</span>'),
            ("fichero", f'<span style="color:{dim}">creado {fmt_date(iso_local(r["ctime"]), True) if r["ctime"] else "—"}<br>'
                        f'modificado {fmt_date(iso_local(r["mtime"]), True) if r["mtime"] else "—"}</span>'),
            ("imagen", img),
            ("duración", dur),
            ("cámara", html_escape(r["camera"]) if r["camera"] else None),
            ("audio", audio),
            ("tamaño", fmt_size(r["size"]) + (f' <span style="color:{dim}">· {r["bitrate"] / 1e6:.0f} Mb/s</span>'
                                              if r["bitrate"] else "")),
            ("tipo", KIND_LABEL.get(r["kind"], r["kind"]) + f' · .{r["ext"]}'),
            ("auxiliares", side_txt),
        ] + rec_extra
        if r["probe"] == 0 and r["kind"] in ("video", "audio", "photo", "raw"):
            rows.append(("estado", f'<span style="color:{sk.hex("warning-text")}">pendiente de analizar</span>'))
        elif r["probe"] == 2:
            rows.append(("estado", f'<span style="color:{sk.hex("error-text")}">no se pudo leer; puede que el fichero esté dañado</span>'))
        self.kv.setText(self._kv(rows))
        self.tags.show()
        self.tags.set_tags(self.lib.tags_for("file", r["id"]))
        self.stars.show()
        self.stars.set_value(r["rating"])
        self.notes_head.show()
        self.notes.show()
        self.notes.blockSignals(True)
        if not self._preserve_notes:
            self.notes.setPlainText(r["notes"] or "")
        self.notes.blockSignals(False)
        # transcripción
        t = self.lib.transcript(r["id"]) if r["tr_state"] == 1 else None
        if t and t.get("segments"):
            self.tr_head.show()
            self.tr.show()
            self.tr.setText(self._render_transcript(t["segments"]))
        elif r["kind"] in ("video", "audio") and r["tr_state"] == 2:
            self.tr_head.show()
            self.tr.show()
            self.tr.setText(f'<span style="color:{dim}">Sin voz detectada</span>')
        else:
            self.tr_head.hide()
            self.tr.hide()
        # acciones
        self._clear_actions()
        served = root is not None
        if served:
            self._add_action("Reproducir", "play", lambda: self.state.open_file(r))
            self._add_action("Carpeta", "open", lambda: self.state.reveal(row=r))
        else:
            self._add_action(f"Conecta {r['disk_name']}", "plug", None, enabled=False,
                             tip="El disco no está conectado. Pínchalo para reproducir o copiar.")
        self._add_action("A cesta", "basket", lambda: self.basket_cb and self.basket_cb([r["id"]]))
        self._add_action("Copiar ruta", "copy", lambda: QGuiApplication.clipboard().setText(
            (letter or r["disk_name"]) + "\\" + r["path"]))
        if on and r["kind"] in ("video", "audio") and self.transcribe_cb:
            self._add_action("Transcribir", "wave", lambda: self.transcribe_cb(r["disk_id"], [r["id"]]))

    def _render_transcript(self, segs):
        sk = S.current()
        color = sk.hex("text-selection")
        words: list[str] = []
        seen = set()
        for w in sorted((w for w in self.highlight if len(w) >= 3), key=len, reverse=True):
            esc = html_escape(w)
            if esc not in seen:
                seen.add(esc)
                words.append(_accent_rx(esc))
        rx = re.compile("|".join(f"(?:{p})" for p in words), re.IGNORECASE) if words else None
        out = []
        for s in segs[:400]:
            t = int(s.get("start", 0))
            txt = html_escape(s.get("text", "").strip())
            if rx is not None:
                txt = rx.sub(lambda m: f'<span style="background:{color}">{m.group(0)}</span>', txt)
            out.append(f'<span style="color:{sk.hex("text-secondary")}">{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}</span> {txt}')
        return "<br>".join(out)

    def show_folder(self, f):
        self.flush_notes()
        fresh = self.lib.folder(f["id"])
        if fresh is not None:
            f = fresh
        sk = S.current()
        self.cur = ("folder", f)
        self._notes_target = ("folder", f["id"])
        self._notes_dirty = False
        self.big.hide()
        d = self.lib.disk(f["disk_id"])
        self._set_title(html_escape(f["name"] or d["name"]))
        letter = self.state.letter(f["disk_id"])
        root = self.state.source_root(f["disk_id"])
        if letter:
            disk_txt = f' <span style="color:{sk.hex("accent-text")}">conectado en {letter}</span>'
        elif self.state.via_backup(f["disk_id"]):
            disk_txt = f' <span style="color:{sk.hex("accent-text")}">desde su copia en {root[:2]}</span>'
        else:
            disk_txt = ""
        rows = [
            ("disco", html_escape(d["name"]) + disk_txt),
            ("ruta", brk(html_escape(f["path"] or "/"))),
            ("jornada", fmt_date(f["date_hint"]) if f["date_hint"] else None),
            ("contenido", f'{fmt_int(f["file_count"])} ficheros · {fmt_size(f["total_size"])}'),
            ("material", fmt_dur(f["media_seconds"], True) if f["media_seconds"] else None),
        ]
        self.kv.setText(self._kv(rows))
        self.tags.show()
        self.tags.set_tags(self.lib.tags_for("folder", f["id"]))
        self.stars.hide()
        self.notes_head.show()
        self.notes.show()
        self.notes.blockSignals(True)
        if not self._preserve_notes:
            self.notes.setPlainText(f["notes"] or "")
        self.notes.blockSignals(False)
        self.tr.hide()
        self.tr_head.hide()
        self._clear_actions()
        self._add_action("Explorar", "folder", lambda: self.state.open_folder_requested.emit(f["id"]))
        if root is not None:
            self._add_action("Abrir en Windows", "open", lambda: self.state.reveal(folder_row=f))

    def show_multi(self, ids):
        self.flush_notes()
        self._notes_target = None
        self._notes_dirty = False
        sk = S.current()
        self.cur = ("multi", ids)
        totals = self.lib.selection_totals(ids)
        size, dur, disks = totals["size"], totals["seconds"], totals["disks"]
        self._set_title(f"{fmt_int(len(ids))} elementos")
        self.big.hide()
        self.kv.setText(self._kv([("tamaño", fmt_size(size)), ("material", fmt_dur(dur, True)),
                                  ("discos", html_escape(", ".join(disks)))]))
        self.tags.show()
        self.tags.set_tags([])
        self.stars.show()
        self.stars.set_value(0)
        self.notes.hide()
        self.notes_head.hide()
        self.tr.hide()
        self.tr_head.hide()
        self._clear_actions()
        self._add_action("Añadir a cesta", "basket", lambda: self.basket_cb and self.basket_cb(list(ids)))

    # ------------------------------------------------------------------
    def _ids(self):
        if not self.cur:
            return "file", []
        k, o = self.cur
        if k == "file":
            return "file", [o["id"]]
        if k == "folder":
            return "folder", [o["id"]]
        return "file", list(o)

    def _add_tag(self):
        typ, ids = self._ids()
        if not ids:
            return
        dlg = QInputDialog(self)
        dlg.setWindowTitle("Etiqueta")
        dlg.setLabelText("Nueva etiqueta (sin #):")
        dlg.setComboBoxEditable(True)
        dlg.setComboBoxItems([""] + self.lib.tag_names())
        if dlg.exec():
            name = dlg.textValue().strip()
            if name:
                for t in re.split(r"[,\s]+", name):
                    if t:
                        self.lib.add_tag(typ, ids, t)
                self.state.files_changed.emit(ids if typ == "file" else [])
                self.refresh()
                if self.cur and self.cur[0] == "multi":
                    self.tags.set_tags([t for t in re.split(r"[,\s]+", name) if t])

    def _remove_tag(self, t):
        typ, ids = self._ids()
        for i in ids:
            self.lib.remove_tag(typ, i, t)
        self.state.files_changed.emit(ids if typ == "file" else [])
        self.refresh()

    def _rate(self, v):
        typ, ids = self._ids()
        if typ != "file":
            return
        if len(ids) > 1:
            what = (f"¿Quitar la valoración a {len(ids)} clips?" if not v else
                    f"¿Valorar {len(ids)} clips con {v} de 5?")
            if QMessageBox.question(self, "Valorar", what) != QMessageBox.StandardButton.Yes:
                return
        self.lib.set_rating(ids, v)
        self.state.files_changed.emit(ids)

    def _notes_changed(self):
        self._notes_dirty = True
        self._notes_timer.start(700)

    def flush_notes(self):
        self._notes_timer.stop()
        if not self._notes_dirty or self._notes_target is None:
            return
        kind, oid = self._notes_target
        self._notes_dirty = False
        self.lib.set_notes(kind, oid, self.notes.toPlainText())
        self.state.files_changed.emit([oid] if kind == "file" else [])

    def closeEvent(self, e):
        self.flush_notes()
        super().closeEvent(e)

    def _kv_link(self, href):
        if href == "folder" and self.cur and self.cur[0] == "file":
            self.state.open_folder_requested.emit(self.cur[1]["folder_id"])
