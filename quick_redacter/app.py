"""GUI entry point."""

from __future__ import annotations

import sys


def main() -> int:
    from .offline import enforce_offline

    enforce_offline()

    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    from . import APP_NAME
    from .gui.main_window import MainWindow

    class App(QApplication):
        """Handles macOS 'Open With' / drop-on-Dock-icon file events."""

        window: MainWindow | None = None
        pending: str | None = None

        def event(self, ev):
            if ev.type() == QEvent.FileOpen:
                path = ev.file()
                if self.window is not None:
                    self.window.open_path(path)
                else:
                    self.pending = path
                return True
            return super().event(ev)

    app = App(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("Tech in EMS")
    win = MainWindow()
    app.window = win
    win.show()
    if app.pending:
        win.open_path(app.pending)
    for arg in sys.argv[1:]:
        if arg.lower().endswith(".pdf"):
            win.open_path(arg)
            break
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
