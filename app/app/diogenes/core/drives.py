"""Detección de unidades en Windows mediante la API Win32 (ctypes), sin dependencias."""
from __future__ import annotations

import ctypes
import json
import os
import uuid as uuidlib
from ctypes import wintypes
from dataclasses import dataclass, field

from .util import now_iso

ID_FILE = ".diogenes_id"

DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3

BUS_NAMES = {7: "USB", 12: "SD", 13: "MMC", 17: "NVMe", 11: "SATA", 3: "ATA", 10: "SAS", 1: "SCSI", 4: "1394"}

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


@dataclass
class Volume:
    letter: str               # "G:"
    label: str
    serial: str               # número de serie del volumen en hex
    fs: str
    total: int
    free: int
    drive_type: int
    bus: str = ""
    vendor: str = ""
    product: str = ""
    uuid: str | None = None   # contenido de .diogenes_id si existe
    copy_of: str | None = None  # "copia_de" de .diogenes_id: es copia del disco con ese uuid
    is_system: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def root(self) -> str:
        return self.letter + "\\"

    @property
    def external(self) -> bool:
        return self.drive_type == DRIVE_REMOVABLE or self.bus in ("USB", "SD", "MMC", "1394")

    @property
    def model(self) -> str:
        return " ".join(x for x in (self.vendor, self.product) if x).strip()


class STORAGE_PROPERTY_QUERY(ctypes.Structure):
    _fields_ = [("PropertyId", wintypes.DWORD), ("QueryType", wintypes.DWORD), ("Additional", ctypes.c_byte * 1)]


def _bus_info(letter: str) -> tuple[str, str, str]:
    """Devuelve (bus, fabricante, producto) consultando el dispositivo de la unidad."""
    CreateFileW = _k32.CreateFileW
    CreateFileW.restype = wintypes.HANDLE
    CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    h = CreateFileW(f"\\\\.\\{letter}", 0, 3, None, 3, 0, None)
    INVALID = wintypes.HANDLE(-1).value
    if not h or h == INVALID:
        return "", "", ""
    try:
        q = STORAGE_PROPERTY_QUERY(0, 0)
        buf = (ctypes.c_byte * 1024)()
        ret = wintypes.DWORD()
        ok = _k32.DeviceIoControl(wintypes.HANDLE(h), 0x2D1400, ctypes.byref(q), ctypes.sizeof(q),
                                  buf, 1024, ctypes.byref(ret), None)
        if not ok:
            return "", "", ""
        raw = bytes(buf)
        import struct
        (_ver, _size, _dt, _dtm, _rem, _cq, vend_off, prod_off, _rev_off, _ser_off, bus) = struct.unpack_from(
            "<IIBBBBIIIII", raw, 0)

        def cstr(off: int) -> str:
            if not off or off >= len(raw):
                return ""
            end = raw.find(b"\x00", off)
            return raw[off:end].decode("ascii", "ignore").strip()

        return BUS_NAMES.get(bus, str(bus)), cstr(vend_off), cstr(prod_off)
    finally:
        _k32.CloseHandle(wintypes.HANDLE(h))


def read_id_info(root: str) -> dict | None:
    """Contenido del .diogenes_id, o None si no existe o no se puede leer."""
    try:
        with open(os.path.join(root, ID_FILE), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def read_id_file(root: str) -> str | None:
    info = read_id_info(root)
    return info.get("uuid") if info else None


def write_id_file(root: str, disk_uuid: str | None = None, name: str = "",
                  copy_of: str | None = None) -> str | None:
    """Escribe el fichero de identidad oculto (temporal, fsync y reemplazo atómico)."""
    disk_uuid = disk_uuid or uuidlib.uuid4().hex
    data = {"uuid": disk_uuid, "catalogo": "Diogenes", "nombre": name, "creado": now_iso()}
    if copy_of is not None:
        data["rol"] = "copia"
        data["copia_de"] = copy_of
    p = os.path.join(root, ID_FILE)
    tmp = p + f".{os.getpid()}.{uuidlib.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(p):
            _k32.SetFileAttributesW(p, 0x80)  # normal, para poder reemplazar
        os.replace(tmp, p)
        _k32.SetFileAttributesW(p, 0x02)  # oculto
        return disk_uuid
    except Exception:
        try:
            os.remove(tmp)
        except FileNotFoundError:  # el temporal no llegó a crearse
            return None
        return None


def list_volumes(with_bus: bool = True) -> list[Volume]:
    out: list[Volume] = []
    mask = _k32.GetLogicalDrives()
    sysdrive = os.environ.get("SystemDrive", "C:").upper()
    old = _k32.SetErrorMode(1)  # no mostrar diálogos de "inserte un disco"
    try:
        for i in range(26):
            if not (mask >> i) & 1:
                continue
            letter = f"{chr(65 + i)}:"
            root = letter + "\\"
            dtype = _k32.GetDriveTypeW(root)
            if dtype not in (DRIVE_REMOVABLE, DRIVE_FIXED):
                continue
            label = ctypes.create_unicode_buffer(261)
            fsname = ctypes.create_unicode_buffer(261)
            serial = wintypes.DWORD()
            maxlen = wintypes.DWORD()
            flags = wintypes.DWORD()
            if not _k32.GetVolumeInformationW(root, label, 261, ctypes.byref(serial), ctypes.byref(maxlen),
                                              ctypes.byref(flags), fsname, 261):
                continue
            free = ctypes.c_ulonglong()
            total = ctypes.c_ulonglong()
            _k32.GetDiskFreeSpaceExW(root, None, ctypes.byref(total), ctypes.byref(free))
            v = Volume(letter=letter, label=label.value, serial=f"{serial.value:08X}", fs=fsname.value,
                       total=total.value, free=free.value, drive_type=dtype,
                       is_system=(letter.upper() == sysdrive))
            if with_bus:
                try:
                    v.bus, v.vendor, v.product = _bus_info(letter)
                except Exception:
                    pass
            info = read_id_info(root)
            if info:
                v.uuid = info.get("uuid")
                v.copy_of = info.get("copia_de")
            out.append(v)
    finally:
        _k32.SetErrorMode(old)
    return out


def quick_signature() -> tuple:
    """Firma barata del conjunto de unidades montadas (para vigilar cambios)."""
    return (_k32.GetLogicalDrives(),)
