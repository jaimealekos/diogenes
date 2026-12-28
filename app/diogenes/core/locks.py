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


def _read_pid(path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


class DiskLock:
    def __init__(self, disk_id: int, kind: str = "disk"):
        d = paths.DATA / "locks"
        d.mkdir(parents=True, exist_ok=True)
        self.path = d / f"{kind}_{disk_id}.lock"
        self.held = False

    def holder(self) -> int | None:
        pid = _read_pid(self.path)
        return pid if pid is not None and _alive(pid) else None

    def acquire(self) -> bool:
        for _ in range(10):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    raw = self.path.read_text().strip()
                except FileNotFoundError:
                    continue
                except OSError:
                    return False
                try:
                    pid = int(raw)
                except ValueError:
                    pid = 0
                if pid > 0 and _alive(pid):
                    if pid == os.getpid():
                        self.held = True
                        return True
                    return False
                try:
                    os.unlink(self.path)
                except FileNotFoundError:
                    continue
                except OSError:
                    return False
                continue
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
            self.held = True
            return True
        return False

    def release(self) -> None:
        if self.held:
            try:
                self.path.unlink()
            except FileNotFoundError:
                self.held = False
                return
            self.held = False
