"""Arranque de la interfaz."""
from __future__ import annotations

import ctypes
import os
import sys
import traceback


def run() -> int:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .. import paths

    paths.ensure_dirs()
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Diogenes.Archivo.1")
    except Exception:
        pass
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("Diogenes")
    app.setOrganizationName("Diogenes")
    app.setStyle("Fusion")

    from ..core.settings import Settings
    from . import skin as S
    from .appearance import Appearance
    appearance = Appearance(app, Settings()["appearance"])
    app.setWindowIcon(S.current().app_icon())

    def excepthook(t, v, tb):
        msg = "".join(traceback.format_exception(t, v, tb))
        if QApplication.closingDown() or "has been deleted" in str(v) or "already deleted" in str(v):
            # restos del cierre de la ventana: se anotan, pero no se molesta al usuario
            try:
                (paths.DATA / "error.log").open("a", encoding="utf-8").write("[cierre] " + msg + "\n")
            except Exception:
                pass
            return
        try:
            (paths.DATA / "error.log").open("a", encoding="utf-8").write(msg + "\n")
        except Exception:
            pass
        sys.__stderr__ and sys.__stderr__.write(msg)
        QMessageBox.warning(None, "Diogenes", f"Algo ha fallado (queda anotado en data/error.log):\n\n{v}")

    sys.excepthook = excepthook

    from .mainwindow import MainWindow
    w = MainWindow(appearance)
    w.show()
    return app.exec()
