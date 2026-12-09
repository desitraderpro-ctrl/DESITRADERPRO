import multiprocessing
import os
import socket
import threading

import uvicorn


def main():
    multiprocessing.freeze_support()
    # The live analyses already run concurrently. Avoid a second pool of
    # OpenBLAS threads and their memory reservations in the desktop host.
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    # Both News Hunter FX tabs use one provider profile and site. Chromium can
    # share their renderer while keeping the local dashboard in its own profile.
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--process-per-site")
    from PySide6.QtCore import Qt, QTimer, QUrl
    from PySide6.QtGui import QIcon
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QMessageBox, QStackedWidget

    from .app import ROOT, create_app
    from .desktop_page import DashboardPage
    from .newshunter_browser import NewsHunterBrowser

    app = QApplication([])
    app.setApplicationName("DESITRADERPRO EA")
    app.setOrganizationName("DESITRADERPRO")
    icon = QIcon(str(ROOT / "web" / "public" / "brand" / "app.ico"))
    app.setWindowIcon(icon)
    # Never attach the desktop to an unknown existing listener.
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", 8765)) == 0:
            QMessageBox.warning(
                None,
                "DESITRADERPRO EA",
                "Port 8765 is in use. Close the existing DESITRADERPRO host before launching the desktop.",
            )
            return
    host_app = create_app()
    server = uvicorn.Server(
        uvicorn.Config(
            host_app,
            host="127.0.0.1",
            port=8765,
            access_log=False,
            proxy_headers=False,
            log_config=None,
            ws_per_message_deflate=False,
            timeout_graceful_shutdown=8,
        )
    )
    thread = threading.Thread(target=server.run, name="windows-host")
    thread.start()

    class Window(QMainWindow):
        def closeEvent(self, event):
            result = QMessageBox.question(
                self,
                "Stop Windows host?",
                "Closing this app stops monitoring on this PC. Existing broker positions remain open. Stop the host?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if result == QMessageBox.StandardButton.Yes:
                official_browser.close()
                server.should_exit = True
                event.accept()
            else:
                event.ignore()

    window = Window()
    window.setWindowTitle("DESITRADERPRO EA")
    window.resize(1440, 940)
    view = QWebEngineView()
    view.setPage(DashboardPage(view, lambda: host_app.state.newshunter.terminal_origin))
    official_browser = NewsHunterBrowser(
        view, host_app.state.newshunter.data / 'official-browser',
        host_app.state.newshunter.browser, host_app.state.newshunter.offer_terminal,
        host_app.state.newshunter.offer_gold_reference)
    pages = QStackedWidget(window)
    startup = QLabel("Starting the local Windows hostâ€¦", pages)
    startup.setAlignment(Qt.AlignmentFlag.AlignCenter)
    startup.setWordWrap(True)
    pages.addWidget(startup)
    pages.addWidget(view)
    window.setCentralWidget(pages)
    timer = QTimer(window)

    def ready():
        if server.started:
            timer.stop()
            pages.setCurrentWidget(view)
            view.setUrl(QUrl("http://127.0.0.1:8765"))
        elif not thread.is_alive():
            timer.stop()
            startup.setText("The local Windows host stopped before startup completed. "
                            "Close this window, check the workspace and port 8765, and relaunch.")

    timer.timeout.connect(ready)
    timer.start(100)
    window.show()
    app.exec()
    official_browser.close()
    server.should_exit = True
    # Finish the ASGI lifespan while Python can still schedule cleanup work.
    thread.join()


if __name__ == "__main__":
    main()
