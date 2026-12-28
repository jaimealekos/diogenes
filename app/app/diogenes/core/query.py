"""Intérprete de búsquedas estilo terminal -> SQL.

Ejemplos:
  pleno --res 4k --desde 2019
  "rodea el congreso" --cam canon --dur >30s
  #entrevista --est >=4 --dice "presupuestos"
  manifestación -carga --tipo foto --disco RAW-1

Palabras sueltas: buscan en nombre de fichero y en la ruta (carpetas), sin acentos.
"-palabra" excluye. "#etiqueta" filtra por etiqueta.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .util import norm

FLAG_HELP = [
    ("--res", "4k · fhd · hd · sd · >=1080 · 1920x1080", "resolución"),
    ("--desde", "2019 · 2019-03 · 14/03/2019", "fecha de rodaje desde"),
    ("--hasta", "2021 · 2021-06-30", "fecha de rodaje hasta"),
    ("--fecha", "2021-03-14 · 03/2021 · 2014", "día, mes o año concreto"),
    ("--dur", ">5m · <30s · 1m-10m", "duración"),
    ("--fps", "25 · 50 · >30", "fotogramas por segundo"),
    ("--cam", "canon · a7s · 5d", "cámara"),
    ("--codec", "h264 · hevc · prores", "códec de vídeo"),
    ("--tipo", "video · foto · raw · audio · doc · otro · todo", "tipo de fichero"),
    ("--ext", "mov · mp4 · cr2", "extensión"),
    ("--disco", "nombre del disco", "disco"),
    ("--col", "nombre de colección", "colección"),
    ("--tag", "entrevista (o #entrevista)", "etiqueta"),
    ("--est", ">=3 · 5", "valoración en estrellas"),
    ("--tam", ">1gb · <100mb", "tamaño"),
    ("--dice", "\"texto\"", "lo que se dice (transcripción)"),
    ("--parece", "\"plano aéreo de playa\"", "búsqueda visual por contenido"),
    ("--cesta", "nombre de cesta", "clips de una cesta"),
    ("--orden", "fecha · +fecha · nombre · tam · dur · res", "orden (+ ascendente, - descendente)"),
    ("--notas", "\"texto\"", "buscar en notas"),
]

FLAG_ALIASES = {
    "-r": "--res", "--resolucion": "--res", "--resolución": "--res",
    "--desde": "--desde", "--hasta": "--hasta", "--fecha": "--fecha", "--dia": "--fecha", "--día": "--fecha",
    "--año": "--fecha", "--ano": "--fecha",
    "--duracion": "--dur", "--duración": "--dur",
    "--camara": "--cam", "--cámara": "--cam",
    "--disk": "--disco", "--coleccion": "--col", "--colección": "--col",
    "--etiqueta": "--tag", "--estrellas": "--est", "--tamaño": "--tam", "--tamano": "--tam",
    "--transcripcion": "--dice", "--visual": "--parece",
}

_TOKEN = re.compile(r'''-{1,2}[^\s=]+=(?:"[^"]*"|'[^']*'|[^\s]*)|"[^"]*"|'[^']*'|\S+''')


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like(text: str) -> str:
    return f"%{_escape_like(text)}%"


def _like_spaced(text: str) -> str:
    parts = [_escape_like(p) for p in text.split()]
    return "%" + "%".join(parts) + "%"


@dataclass
class Query:
    words: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    flags: dict[str, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    visual: str | None = None
    order: str = "fecha"

    def describe(self) -> list[tuple[str, str]]:
        out = []
        if self.words:
            out.append(("nombre", " ".join(self.words)))
        for w in self.excluded:
            out.append(("sin", w))
        for k, vs in self.flags.items():
            for v in vs:
                out.append((k.lstrip("-"), v))
        return out


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text or "")]


def _unq(t: str) -> str:
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        return t[1:-1]
    return t


def parse(text: str) -> Query:
    q = Query()
    toks = tokenize(text)
    if toks and toks[0].lower() in ("buscar", "busca", "find", "ls"):
        toks = toks[1:]
    i = 0
    while i < len(toks):
        t = toks[i]
        tl = t.lower()
        if tl.startswith("--") or (tl.startswith("-") and tl in FLAG_ALIASES):
            key, val = tl, None
            if "=" in tl:
                key, val = t.split("=", 1)
                key = key.lower()
            key = FLAG_ALIASES.get(key, key)
            if val is None:
                if i + 1 < len(toks) and not toks[i + 1].startswith("--"):
                    val = toks[i + 1]
                    i += 1
                    # permitir operadores separados: --dur > 5m
                    if val in (">", "<", ">=", "<=", "=") and i + 1 < len(toks):
                        val = val + toks[i + 1]
                        i += 1
                else:
                    val = ""
            val = _unq(val)
            if key == "--parece":
                q.visual = val
            elif key == "--orden":
                q.order = val.lower() or "fecha"
            else:
                q.flags.setdefault(key, []).append(val)
        elif t.startswith("#") and len(t) > 1:
            q.flags.setdefault("--tag", []).append(t[1:])
        elif t.startswith("-") and len(t) > 1 and not t[1].isdigit():
            q.excluded.append(_unq(t[1:]))
        else:
            q.words.append(_unq(t))
        i += 1
    return q


# ------------------------------------------------------------------------- componer y descomponer
def compose(words: str, excluded: list[str], conditions: list[tuple[str, str]], order: str = "fecha") -> str:
    """Construye una orden a partir de las piezas de la búsqueda avanzada."""
    parts: list[str] = []
    w = (words or "").strip()
    if w:
        parts.append(w)
    for ex in excluded:
        for x in str(ex).split():
            parts.append("-" + x)
    for key, value in conditions:
        val = str(value).replace('"', "").strip()
        if not val:
            continue
        if re.search(r"\s", val):
            val = f'"{val}"'
        parts.append(f"{key} {val}")
    o = (order or "").strip()
    if o and o != "fecha":
        parts.append(f"--orden {o}")
    return " ".join(parts)


def decompose(text: str) -> tuple[str, list[str], list[tuple[str, str]], str]:
    """Separa una orden en las piezas que edita la búsqueda avanzada."""
    q = parse(text)
    words = " ".join(f'"{w}"' if " " in w else w for w in q.words)
    conditions = [(k, v) for k, vs in q.flags.items() for v in vs]
    if q.visual:
        conditions.append(("--parece", q.visual))
    return words, list(q.excluded), conditions, q.order


# ------------------------------------------------------------------------- helpers de valores
def _op_num(val: str, unit_fn) -> tuple[str, float, float | None] | None:
    """'>5m' -> ('>', 300, None); '1m-5m' -> ('between', 60, 300); '25' -> ('=', 25)."""
    v = val.strip().lower().replace(",", ".")
    m = re.match(r"^(>=|<=|>|<|=)?\s*([^\s-]+)\s*(?:-\s*(\S+))?$", v)
    if not m:
        return None
    op, a, b = m.group(1) or "=", m.group(2), m.group(3)
    try:
        av = unit_fn(a)
        if b:
            return ("between", av, unit_fn(b))
        return (op, av, None)
    except Exception:
        return None


def parse_duration(s: str) -> float:
    s = s.strip().lower()
    if ":" in s:
        parts = [float(x) for x in s.split(":")]
        tot = 0.0
        for p in parts:
            tot = tot * 60 + p
        return tot
    m = re.match(r"^([\d.]+)\s*(h|m|min|s|seg)?$", s)
    if not m:
        raise ValueError(s)
    n = float(m.group(1))
    u = m.group(2) or "s"
    return n * (3600 if u == "h" else 60 if u in ("m", "min") else 1)


def parse_size(s: str) -> float:
    m = re.match(r"^([\d.]+)\s*(b|kb|k|mb|m|gb|g|tb|t)?$", s.strip().lower())
    if not m:
        raise ValueError(s)
    n = float(m.group(1))
    u = (m.group(2) or "mb")[0]
    return n * {"b": 1, "k": 1e3, "m": 1e6, "g": 1e9, "t": 1e12}[u]


def parse_date_bounds(s: str) -> tuple[str, str] | None:
    """Devuelve (desde, hasta_exclusivo) como 'AAAA-MM-DD'."""
    s = s.strip()
    m = re.match(r"^(\d{4})$", s)
    if m:
        y = int(m.group(1))
        if not 1 <= y <= 9999:
            return None
        return f"{y:04d}-01-01", f"{y + 1:04d}-01-01"
    m = re.match(r"^(\d{4})[-/.](\d{1,2})$", s) or None
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        try:
            return _month(y, mo)
        except (ValueError, OverflowError):
            return None
    m = re.match(r"^(\d{1,2})[-/.](\d{4})$", s)
    if m:
        try:
            return _month(int(m.group(2)), int(m.group(1)))
        except (ValueError, OverflowError):
            return None
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", s)
    if m:
        try:
            return _day(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except (ValueError, OverflowError):
            return None
    m = re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$", s)
    if m:
        try:
            return _day(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except (ValueError, OverflowError):
            return None
    return None


def _month(y: int, mo: int) -> tuple[str, str]:
    if not 1 <= y <= 9999 or not 1 <= mo <= 12:
        raise ValueError("fecha imposible")
    ny, nm = (y + 1, 1) if mo == 12 else (y, mo + 1)
    return f"{y:04d}-{mo:02d}-01", f"{ny:04d}-{nm:02d}-01"


def _day(y: int, mo: int, d: int) -> tuple[str, str]:
    from datetime import date, timedelta
    a = date(y, mo, d)
    return a.isoformat(), (a + timedelta(days=1)).isoformat()


RES_CLASSES = {
    "sd": ("MIN(f.width,f.height) < 720", None),
    "hd": ("MIN(f.width,f.height) >= 720 AND MAX(f.width,f.height) < 1900", None),
    "fhd": ("MAX(f.width,f.height) >= 1900 AND MAX(f.width,f.height) < 2500", None),
    "1080": ("MAX(f.width,f.height) >= 1900 AND MAX(f.width,f.height) < 2500", None),
    "1080p": ("MAX(f.width,f.height) >= 1900 AND MAX(f.width,f.height) < 2500", None),
    "720": ("MIN(f.width,f.height) >= 720 AND MAX(f.width,f.height) < 1900", None),
    "2k": ("MAX(f.width,f.height) >= 2500 AND MAX(f.width,f.height) < 3800", None),
    "2.7k": ("MAX(f.width,f.height) >= 2500 AND MAX(f.width,f.height) < 3800", None),
    "4k": ("MAX(f.width,f.height) >= 3800", None),
    "uhd": ("MAX(f.width,f.height) >= 3800", None),
    "6k": ("MAX(f.width,f.height) >= 5700", None),
    "8k": ("MAX(f.width,f.height) >= 7600", None),
    "vertical": ("f.height > f.width", None),
    "horizontal": ("f.width >= f.height", None),
}

KIND_WORDS = {
    "video": "video", "vídeo": "video", "videos": "video", "vídeos": "video", "clip": "video", "clips": "video",
    "foto": "photo", "fotos": "photo", "imagen": "photo", "imagenes": "photo", "imágenes": "photo",
    "raw": "raw", "audio": "audio", "audios": "audio", "sonido": "audio",
    "doc": "doc", "docs": "doc", "documento": "doc", "documentos": "doc",
    "otro": "other", "otros": "other", "auxiliar": "sidecar",
}

ORDER_SQL = {
    "fecha": "f.shoot_date", "nombre": "f.name COLLATE NOCASE", "tam": "f.size", "tamaño": "f.size",
    "dur": "f.duration", "duracion": "f.duration", "res": "f.width*f.height", "ruta": "f.path COLLATE NOCASE",
    "disco": "d.name COLLATE NOCASE", "est": "f.rating", "cam": "f.camera",
}


def build_sql(q: Query, limit: int = 200000) -> tuple[str, list]:
    where: list[str] = []
    args: list = []
    joins: list[str] = ["JOIN disks d ON d.id = f.disk_id", "LEFT JOIN collections c ON c.id = d.collection_id"]

    # texto libre
    fts_terms = []
    notes_terms = []
    for w in q.words:
        nw = norm(w).strip()
        if not nw:
            continue
        if len(nw) >= 3:
            fts_terms.append('"' + nw.replace('"', '""') + '"')
            notes_terms.append(nw)
        else:
            where.append("f.norm LIKE ? ESCAPE '\\'")
            args.append(_like(nw))
    if fts_terms:
        where.append("(f.id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH ?) OR ("
                     + " AND ".join(["norm(f.notes) LIKE ? ESCAPE '\\'"] * len(notes_terms)) + "))")
        args.append(" AND ".join(fts_terms))
        args.extend(_like(t) for t in notes_terms)
    for w in q.excluded:
        nw = norm(w)
        if nw:
            where.append("f.norm NOT LIKE ? ESCAPE '\\'")
            args.append(_like(nw))

    kinds_shown = None
    for key, vals in q.flags.items():
        for val in vals:
            v = val.strip()
            vl = norm(v)
            if key == "--res":
                if vl in RES_CLASSES:
                    where.append(RES_CLASSES[vl][0])
                else:
                    m = re.match(r"^(\d{3,5})\s*x\s*(\d{3,5})$", vl)
                    if m:
                        where.append("f.width=? AND f.height=?")
                        args += [int(m.group(1)), int(m.group(2))]
                    else:
                        r = _op_num(vl.replace("p", ""), float)
                        if r:
                            op, a, b = r
                            if op == "between":
                                where.append("MIN(f.width,f.height) BETWEEN ? AND ?")
                                args += [a, b]
                            else:
                                where.append(f"MIN(f.width,f.height) {op} ?")
                                args.append(a)
                        else:
                            q.errors.append(f"resolución no entendida: {v}")
            elif key in ("--desde", "--hasta", "--fecha"):
                try:
                    b = parse_date_bounds(v)
                except (ValueError, OverflowError):
                    b = None
                if not b:
                    q.errors.append(f"fecha no entendida: {v}")
                    continue
                if key == "--desde":
                    where.append("f.shoot_date >= ?")
                    args.append(b[0])
                elif key == "--hasta":
                    where.append("f.shoot_date < ?")
                    args.append(b[1])
                else:
                    where.append("f.shoot_date >= ? AND f.shoot_date < ?")
                    args += [b[0], b[1]]
            elif key == "--dur":
                r = _op_num(vl, parse_duration)
                if not r:
                    q.errors.append(f"duración no entendida: {v}")
                    continue
                op, a, b = r
                if op == "between":
                    where.append("f.duration BETWEEN ? AND ?")
                    args += [a, b]
                elif op == "=":
                    where.append("f.duration >= ?")
                    args.append(a)
                else:
                    where.append(f"f.duration {op} ?")
                    args.append(a)
            elif key == "--fps":
                r = _op_num(vl.replace("p", "").replace("i", ""), float)
                if not r:
                    q.errors.append(f"fps no entendido: {v}")
                    continue
                op, a, b = r
                if op == "between":
                    where.append("f.fps BETWEEN ? AND ?")
                    args += [a - 0.05, b + 0.05]
                elif op == "=":
                    where.append("ABS(f.fps - ?) < 0.6")
                    args.append(a)
                else:
                    where.append(f"f.fps {op} ?")
                    args.append(a)
            elif key == "--cam":
                where.append("LOWER(f.camera) LIKE ? ESCAPE '\\'")
                args.append(_like_spaced(vl))
            elif key == "--codec":
                where.append("LOWER(f.vcodec) LIKE ? ESCAPE '\\'")
                args.append(_like(vl))
            elif key == "--tipo":
                if vl in ("todo", "todos", "all"):
                    kinds_shown = "all"
                    continue
                ks = [KIND_WORDS.get(x.strip()) for x in vl.split(",")]
                ks = [k for k in ks if k]
                if not ks:
                    q.errors.append(f"tipo no entendido: {v}")
                    continue
                where.append("f.kind IN (" + ",".join("?" * len(ks)) + ")")
                args += ks
                kinds_shown = "explicit"
            elif key == "--ext":
                exts = [x.strip().lstrip(".") for x in vl.split(",") if x.strip()]
                where.append("f.ext IN (" + ",".join("?" * len(exts)) + ")")
                args += exts
                kinds_shown = kinds_shown or "explicit"
            elif key == "--disco":
                where.append("(norm(d.name) LIKE ? ESCAPE '\\' OR norm(d.label) LIKE ? ESCAPE '\\')")
                args += [_like(vl), _like(vl)]
            elif key == "--col":
                where.append("(CASE WHEN EXISTS (SELECT 1 FROM collections c2 WHERE norm(c2.name)=?) "
                             "THEN norm(c.name)=? ELSE norm(c.name) LIKE ? ESCAPE '\\' END)")
                args += [vl, vl, _like(vl)]
            elif key == "--tag":
                where.append("(f.id IN (SELECT tl.obj_id FROM taglinks tl JOIN tags t ON t.id=tl.tag_id "
                             "WHERE tl.obj_type='file' AND norm(t.name) LIKE ? ESCAPE '\\') OR f.folder_id IN "
                             "(SELECT tl.obj_id FROM taglinks tl JOIN tags t ON t.id=tl.tag_id "
                             "WHERE tl.obj_type='folder' AND norm(t.name) LIKE ? ESCAPE '\\'))")
                args += [_escape_like(vl), _escape_like(vl)]
            elif key == "--est":
                r = _op_num(vl.replace("*", "").replace("★", ""), float)
                if r:
                    op, a, b = r
                    if op == "=":
                        op = ">="
                    if op == "between":
                        where.append("f.rating BETWEEN ? AND ?")
                        args += [a, b]
                    else:
                        where.append(f"f.rating {op} ?")
                        args.append(a)
                else:
                    q.errors.append(f"valoración no entendida: {v}")
            elif key == "--tam":
                r = _op_num(vl, parse_size)
                if r:
                    op, a, b = r
                    if op == "between":
                        where.append("f.size BETWEEN ? AND ?")
                        args += [a, b]
                    else:
                        where.append(f"f.size {'>=' if op == '=' else op} ?")
                        args.append(a)
                else:
                    q.errors.append(f"tamaño no entendido: {v}")
            elif key == "--dice":
                if v:
                    terms = " ".join('"' + t.replace('"', '') + '"' for t in v.split())
                    where.append("f.id IN (SELECT rowid FROM transcripts_fts WHERE transcripts_fts MATCH ?)")
                    args.append(terms)
            elif key == "--cesta":
                where.append("f.id IN (SELECT bi.file_id FROM basket_items bi JOIN baskets b ON b.id=bi.basket_id "
                             "WHERE CASE WHEN EXISTS (SELECT 1 FROM baskets b2 WHERE norm(b2.name)=?) "
                             "THEN norm(b.name)=? ELSE norm(b.name) LIKE ? ESCAPE '\\' END)")
                args += [vl, vl, _like(vl)]
                kinds_shown = kinds_shown or "all"
            elif key == "--notas":
                where.append("norm(f.notes) LIKE ? ESCAPE '\\'")
                args.append(_like(vl))
            else:
                q.errors.append(f"opción desconocida: {key}")

    if kinds_shown is None:
        where.append("f.kind NOT IN ('sidecar','card')")

    order = (q.order or "fecha").strip().lower()
    sign = ""
    if order[:1] in "+-":
        sign, order = order[0], order[1:]
    if sign == "+":
        desc = False
    elif sign == "-":
        desc = True
    else:
        desc = order not in ("nombre", "ruta", "disco", "cam")
    col = ORDER_SQL.get(order, "f.shoot_date")
    sql = ("SELECT f.id FROM files f " + " ".join(joins)
           + (" WHERE " + " AND ".join(where) if where else "")
           + f" ORDER BY {col} {'DESC' if desc else 'ASC'}, f.path LIMIT {int(limit)}")
    return sql, args
