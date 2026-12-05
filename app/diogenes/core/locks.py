"""Bloqueo entre procesos: un disco solo puede escanearse desde un proceso a la vez."""
from __future__ import annotations

import ctypes
import os

from .. import paths


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(h)
    return code.value == 259  # STILL_ACTIVE


class DiskLock:
    def __init__(self, disk_id: int, kind: str = "disk"):
        d = paths.DATA / "locks"
        d.mkdir(parents=True, exist_ok=True)
        self.path = d / f"{kind}_{disk_id}.lock"
        self.held = False

    def holder(self) -> int | None:
        try:
            pid = int(self.path.read_text().strip() or 0)
            return pid if _alive(pid) else None
        except Exception:
            return None

    def acquire(self) -> bool:
        if self.holder() not in (None, os.getpid()):
            return False
        self.path.write_text(str(os.getpid()))
        self.held = True
        return True

    def release(self) -> None:
        if self.held:
            try:
                self.path.unlink()
            except Exception:
                pass
            self.held = False
