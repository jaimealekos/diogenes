"""Exportar listados: CSV, Excel con miniaturas y PDF con miniaturas; ficha de disco en PDF."""
from __future__ import annotations

import csv
import io
import logging
import re
from datetime import datetime

from PySide6.QtCore import QMarginsF, QRectF, QSizeF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen

from ..core.util import KIND_LABEL, fmt_date, fmt_dur, fmt_fps, fmt_hours, fmt_int, fmt_size, res_label

_log = logging.getLogger(__name__)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_CSV_UNSAFE = ("=", "+", "-", "@", "\t")

HEAD = ["nombre", "disco", "ruta", "fecha rodaje", "origen fecha", "tipo", "resolución", "fps", "duración", "códec",
        "cámara", "tamaño (bytes)", "tamaño", "valoración", "etiquetas", "notas"]


def _csv_safe(value):
    if isinstance(value, str) and value[:1] in _CSV_UNSAFE:
        return "'" + value
    return value


def _xlsx_clean(value):
    if isinstance(value, str):
        return _CONTROL_RE.sub("", value)
    return value


def _force_text(ws, row):
    for cell in ws[row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"
            cell.number_format = "@"


def _thumbs_message(failed: int) -> str:
    if not failed:
        return ""
    msg = f"No se pudieron incluir {failed} miniatura{'s' if failed != 1 else ''} (dañadas o ilegibles)."
    _log.warning(msg)
    return msg


def _check_writable_pdf(path: str) -> None:
    try:
        with open(path, "wb"):
            pass
    except OSError as ex:
        raise OSError(f"No se puede escribir el PDF en {path}: {ex}") from ex


def _row_values(lib, r):
    tags = ", ".join(lib.tags_for("file", r["id"]))
    return [r["name"], r["disk_name"], r["path"], r["shoot_date"] or "", r["shoot_src"] or "",
            KIND_LABEL.get(r["kind"], r["kind"]),
            f"{r['width']}x{r['height']}" if r["width"] else "", fmt_fps(r["fps"], bool(r["interlaced"])) if r["fps"] else "",
            fmt_dur(r["duration"]) if r["duration"] else "", r["vcodec"] or "", r["camera"] or "", r["size"] or 0,
            fmt_size(r["size"]), r["rating"] or "", tags, r["notes"] or ""]


def export_csv(lib, ids, path):
    rows = lib.rows(ids)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(HEAD)
        for i in ids:
            if i in rows:
                w.writerow([_csv_safe(v) for v in _row_values(lib, rows[i])])


def export_xlsx(lib, ids, path, title="Diogenes"):
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XImage
    from openpyxl.styles import Font, PatternFill
    from PIL import Image

    wb = Workbook()
    ws = wb.active
    ws.title = "clips"
    ws.append([_xlsx_clean(v) for v in (["miniatura"] + HEAD)])
    _force_text(ws, 1)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0D1F14")
    ws.column_dimensions["A"].width = 22
    for col, wdt in zip("BCDEFGHIJKLMNOPQ", (24, 16, 50, 18, 10, 10, 12, 8, 10, 10, 18, 14, 10, 8, 20, 30)):
        ws.column_dimensions[col].width = wdt
    rows = lib.rows(ids)
    rn = 2
    failed_thumbs = 0
    for i in ids:
        r = rows.get(i)
        if not r:
            continue
        ws.append([_xlsx_clean(v) for v in ([""] + _row_values(lib, r))])
        _force_text(ws, rn)
        data = lib.thumb(i, 1 if (r["nthumbs"] or 0) > 2 else 0) if r["nthumbs"] else None
        if r["nthumbs"] and not data:
            failed_thumbs += 1
        elif data:
            try:
                im = Image.open(io.BytesIO(data)).convert("RGB")
                im.thumbnail((150, 85))
                b = io.BytesIO()
                im.save(b, "PNG")
                b.seek(0)
                xi = XImage(b)
                ws.add_image(xi, f"A{rn}")
                ws.row_dimensions[rn].height = 66
            except Exception as ex:
                failed_thumbs += 1
                _log.warning("Miniatura del fichero %s no incluida en el XLSX: %s", i, ex)
        rn += 1
    ws.freeze_panes = "B2"
    wb.save(path)
    return _thumbs_message(failed_thumbs)


def export_pdf(lib, ids, path, title="Diogenes"):
    """Hoja de contactos: 3 columnas con miniatura y datos, apta para enviar a producción."""
    _check_writable_pdf(path)
    pdf = QPdfWriter(path)
    pdf.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    pdf.setPageMargins(QMarginsF(12, 12, 12, 12), QPageLayout.Unit.Millimeter)
    pdf.setResolution(150)
    pdf.setTitle(title)
    p = QPainter()
    if not p.begin(pdf):
        raise OSError(f"No se pudo escribir el PDF en {path}.")
    W = pdf.width()
    H = pdf.height()
    cols = 3
    gap = 24
    cw = (W - gap * (cols - 1)) / cols
    th = cw * 9 / 16
    ch = th + 120
    rows_per_page = int((H - 120) // (ch + gap))
    f_title = QFont("Consolas", 14, QFont.Weight.Bold)
    f_b = QFont("Consolas", 8, QFont.Weight.Bold)
    f_s = QFont("Consolas", 7)
    data = lib.rows(ids)
    items = [data[i] for i in ids if i in data]
    page = 0
    per_page = cols * rows_per_page
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    failed_thumbs = 0
    for start in range(0, max(1, len(items)), per_page):
        if page:
            pdf.newPage()
        page += 1
        p.setFont(f_title)
        p.setPen(QColor("#0b3d1e"))
        p.drawText(QRectF(0, 0, W, 50), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        p.setFont(f_s)
        p.setPen(QColor("#666"))
        p.drawText(QRectF(0, 0, W, 50), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   f"{len(items)} elementos · {datetime.now():%d/%m/%Y} · pág. {page}/{total_pages} · Diogenes")
        p.setPen(QPen(QColor("#45c070"), 2))
        p.drawLine(0, 60, W, 60)
        for k, r in enumerate(items[start:start + per_page]):
            cx = (k % cols) * (cw + gap)
            cy = 90 + (k // cols) * (ch + gap)
            rect = QRectF(cx, cy, cw, th)
            p.fillRect(rect, QColor("#111"))
            d = lib.thumb(r["id"], 1 if (r["nthumbs"] or 0) > 2 else 0) if r["nthumbs"] else None
            if r["nthumbs"] and not d:
                failed_thumbs += 1
            elif d:
                img = QImage()
                if img.loadFromData(d):
                    s = img.size().scaled(rect.size().toSize(), Qt.AspectRatioMode.KeepAspectRatio)
                    p.drawImage(QRectF(cx + (cw - s.width()) / 2, cy + (th - s.height()) / 2, s.width(), s.height()),
                                img)
                else:
                    failed_thumbs += 1
                    _log.warning("Miniatura del fichero %s no incluida en el PDF: no se pudo leer", r["id"])
            y = cy + th + 6
            p.setPen(QColor("#000"))
            p.setFont(f_b)
            p.drawText(QRectF(cx, y, cw, 26), Qt.AlignmentFlag.AlignLeft, r["name"])
            p.setFont(f_s)
            p.setPen(QColor("#333"))
            l2 = " · ".join(x for x in [fmt_date(r["shoot_date"], True), res_label(r["width"], r["height"]),
                                         fmt_fps(r["fps"]) if r["fps"] else "", fmt_dur(r["duration"]) if r["duration"] else "",
                                         fmt_size(r["size"])] if x)
            p.drawText(QRectF(cx, y + 26, cw, 24), Qt.AlignmentFlag.AlignLeft, l2)
            p.setPen(QColor("#0b6b30"))
            p.drawText(QRectF(cx, y + 50, cw, 24), Qt.AlignmentFlag.AlignLeft, f"{r['disk_name']}  {r['camera'] or ''}")
            p.setPen(QColor("#777"))
            fm = p.fontMetrics()
            p.drawText(QRectF(cx, y + 74, cw, 24), Qt.AlignmentFlag.AlignLeft,
                       fm.elidedText(r["path"], Qt.TextElideMode.ElideMiddle, int(cw)))
    p.end()
    return _thumbs_message(failed_thumbs)


def export_disk_sheet(lib, did, path):
    _check_writable_pdf(path)
    d = lib.disk(did)
    pdf = QPdfWriter(path)
    pdf.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    pdf.setPageMargins(QMarginsF(15, 15, 15, 15), QPageLayout.Unit.Millimeter)
    pdf.setResolution(150)
    p = QPainter()
    if not p.begin(pdf):
        raise OSError(f"No se pudo escribir el PDF en {path}.")
    W = pdf.width()
    # etiqueta recortable
    lab = QRectF(0, 0, W * 0.62, 260)
    p.setPen(QPen(QColor("#000"), 2, Qt.PenStyle.DashLine))
    p.drawRect(lab)
    p.setFont(QFont("Consolas", 18, QFont.Weight.Bold))
    p.setPen(QColor("#000"))
    p.drawText(lab.adjusted(20, 14, -20, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, d["name"])
    p.setFont(QFont("Consolas", 9))
    txt = (f"{fmt_date(d['date_min'])} → {fmt_date(d['date_max'])}\n"
           f"{fmt_int(d['file_count'])} ficheros · {fmt_size(d['total_size'])} · {fmt_hours(d['media_seconds'])}\n"
           f"serie {d['serial']} · {d['label'] or ''}\n{(d['cameras'] or '')[:70]}")
    p.drawText(lab.adjusted(20, 70, -20, -10), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, txt)
    p.setFont(QFont("Consolas", 7))
    p.setPen(QColor("#888"))
    p.drawText(lab.adjusted(20, 0, -20, -10), Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight,
               "catalogado con Diogenes")
    # índice de carpetas principales
    y = 320
    p.setFont(QFont("Consolas", 11, QFont.Weight.Bold))
    p.setPen(QColor("#000"))
    p.drawText(0, y, "Índice de carpetas")
    y += 30
    p.setFont(QFont("Consolas", 7))
    root = lib.root_folder(did)

    def walk(fid, depth):
        nonlocal y
        for f in lib.subfolders(fid):
            if y > pdf.height() - 40:
                pdf.newPage()
                y = 40
            p.setPen(QColor("#000") if depth == 0 else QColor("#444"))
            p.drawText(int(depth * 40), int(y), f"{f['name']}")
            p.setPen(QColor("#777"))
            p.drawText(QRectF(0, y - 18, W, 22), Qt.AlignmentFlag.AlignRight,
                       f"{fmt_int(f['file_count'])} · {fmt_size(f['total_size'])}")
            y += 22
            if depth < 2:
                walk(f["id"], depth + 1)

    if root:
        walk(root["id"], 0)
    p.end()
