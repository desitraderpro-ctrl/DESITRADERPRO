"""Original website workspaces. Vendor pages never receive the dashboard bridge."""

import json
import logging
import math
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QEventLoop,
    QFile,
    QIODevice,
    QLockFile,
    QObject,
    QRect,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QDesktopServices, QInputMethodEvent, QKeySequence, QShortcut
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .browser_observation import BrowserObservationEngine
from .vendor_policy import (
    DASHBOARD_ORIGIN,
    WEBSITES,
    Website,
    is_dashboard_url,
    navigation_kind,
    public_https_host,
    vendor_host,
)
from .vendor_sessions import SecureSessionManager

LOG = logging.getLogger("desitraderpro.vendor_browser")
STYLE = """
QWidget#vendorWorkspace, QDialog {background:#191a21;color:#eeeef2;font:12px 'Segoe UI';}
QLabel {color:#a2a3ae;background:transparent;}
QPushButton {background:#22232b;color:#eeeef2;border:1px solid #3c3e49;
border-radius:7px;padding:7px 10px;min-height:20px;}
QPushButton:hover {background:#2b2d37;}
QPushButton:focus {border:1px solid #e7be57;}
QLineEdit {background:#14151b;color:#eeeef2;border:1px solid #3c3e49;padding:10px;}
"""


def record(website: Website, event: str, code: int = 0) -> None:
    # Fixed event names and numeric codes only. No URL, title, body or JS console text.
    LOG.getChild(website.key).info(json.dumps({
        "utc": datetime.now(timezone.utc).isoformat(), "vendor": website.key,
        "event": event, "code": code,
    }))


def browser_event_log(website: Website, directory: Path) -> RotatingFileHandler:
    logger = LOG.getChild(website.key)
    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()
    handler = RotatingFileHandler(directory / "browser-events.jsonl", maxBytes=256000,
                                  backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    return handler


class PersistentBrowserProfile(QWebEngineProfile):
    def __init__(self, website: Website, root: Path, parent: QObject):
        self.session = SecureSessionManager(root, website.key)
        self.lock = QLockFile(str(self.session.directory / "browser.lock"))
        if not self.lock.tryLock(0):
            raise RuntimeError("This website session is already open in another application")
        self.log_handler = browser_event_log(website, self.session.directory)
        try:
            record(website, "session_restore_started")
            directory = self.session.restore()
            record(website, "session_restore_succeeded")
            super().__init__("desitraderpro-" + website.key, parent)
            self.setPersistentStoragePath(str(directory))
            self.setCachePath(str(self.session.directory / "cache"))
            self.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
            self.setHttpCacheMaximumSize(32 * 1024 * 1024)
            self.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies
            )
            self.setPersistentPermissionsPolicy(
                QWebEngineProfile.PersistentPermissionsPolicy.AskEveryTime
            )
            self.setSpellCheckEnabled(False)
        except Exception as error:
            # Numeric exception categories aid recovery without logging private paths,
            # archive entries, cookies, tokens, or exception messages.
            error_types = (ModuleNotFoundError, LookupError, OSError, RuntimeError,
                           ValueError, AttributeError, TypeError)
            code = next((i for i, cls in enumerate(error_types, 1) if isinstance(error, cls)), 0)
            record(website, "profile_startup_failed", code)
            LOG.getChild(website.key).removeHandler(self.log_handler)
            self.log_handler.close()
            self.lock.unlock()
            raise


class WebsiteNavigationController:
    def __init__(self, website: Website, workspace: "OriginalWebsiteView"):
        self.website = website
        self.workspace = workspace
        self.approved_hosts: set[str] = set()

    def accepts(self, url: QUrl, main_frame: bool) -> bool:
        # Subframes remain governed by the same safe navigation policy, not by API inspection.
        kind = navigation_kind(self.website, url.toString())
        if kind in ("vendor", "authentication"):
            return True
        host = public_https_host(url.toString())
        if kind == "external" and host in self.approved_hosts:
            return True
        if main_frame:
            if kind == "external":
                QTimer.singleShot(0, lambda: self.choose_external(QUrl(url)))
            else:
                self.workspace.message("Navigation blocked: use a public HTTPS vendor address.")
                record(self.website, "navigation_blocked")
        return False

    def choose_external(self, url: QUrl) -> None:
        if self.workspace.closing:
            return
        host = public_https_host(url.toString())
        if not host or navigation_kind(self.website, url.toString()) != "external":
            return
        prompt = QMessageBox(self.workspace)
        prompt.setWindowTitle("Website navigation")
        prompt.setText(f"{self.website.name} requested navigation to {host}.")
        prompt.setInformativeText("Choose where to open this HTTPS website.")
        embedded = prompt.addButton("Open in this workspace", QMessageBox.ButtonRole.AcceptRole)
        external = prompt.addButton("Open in browser", QMessageBox.ButtonRole.ActionRole)
        prompt.addButton(QMessageBox.StandardButton.Cancel)
        prompt.exec()
        if prompt.clickedButton() == embedded:
            self.approved_hosts.add(host)
            self.workspace.browser.setUrl(url)
        elif prompt.clickedButton() == external:
            QDesktopServices.openUrl(url)


class WebsiteAuthenticationManager:
    """User-directed browser permissions and private entry; no login detection or storage."""

    def __init__(self, workspace: "OriginalWebsiteView"):
        self.workspace = workspace

    def permission(self, request) -> None:
        host = public_https_host(request.origin().toString())
        kind = request.permissionType().name
        if not host or not vendor_host(self.workspace.website, host) or self.workspace.closing:
            request.deny()
            return
        result = QMessageBox.question(
            self.workspace, "Website permission",
            f"Allow {host} to use {kind} for this browser session?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if result == QMessageBox.StandardButton.Yes:
            request.grant()
        else:
            request.deny()
        record(self.workspace.website, "permission_decided")

    def filesystem(self, request) -> None:
        host = public_https_host(request.origin().toString())
        if not host or not vendor_host(self.workspace.website, host):
            request.reject()
            return
        result = QMessageBox.question(
            self.workspace, "Website file access",
            f"Allow {host} to access the file or directory you selected?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        request.accept() if result == QMessageBox.StandardButton.Yes else request.reject()

    def private_entry(self) -> None:
        page = self.workspace.browser.page()
        host = public_https_host(page.url().toString())
        if not host or not vendor_host(self.workspace.website, host):
            self.workspace.message("Open the original vendor authentication page first.")
            return
        dialog = QDialog(self.workspace)
        dialog.setWindowTitle("Private access-code entry")
        dialog.setStyleSheet(STYLE)
        layout = QVBoxLayout(dialog)
        hint = QLabel(
            f"Enter your {self.workspace.website.name} access code.\n"
            "First focus the access-code field in the original website.\n"
            "Send inserts the code into that field; submit it directly on the website.\n"
            "The website controls how its own field displays the inserted text."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        entry = QLineEdit()
        entry.setEchoMode(QLineEdit.EchoMode.Password)
        entry.setMaxLength(512)
        entry.setAccessibleName("Private vendor access code")
        entry.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        layout.addWidget(entry)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Send to website field")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted and page.url().host() == host:
            # A direct user gesture sends an IME commit to the original focused browser field.
            # No DOM access, script injection, clipboard, logging or credential configuration.
            event = QInputMethodEvent()
            event.setCommitString(entry.text())
            self.workspace.browser.setFocus()
            target = self.workspace.browser.focusProxy()
            if target:
                QApplication.sendEvent(target, event)
                self.workspace.message("Code sent to the focused website field · submit directly on the website")
            else:
                self.workspace.message("Focus the original website access-code field and try again")
        entry.clear()
        dialog.deleteLater()


class WebsiteConnectionMonitor(QObject):
    changed = Signal(str)

    def __init__(self, website: Website, browser: QWebEngineView, parent: QObject):
        super().__init__(parent)
        self.website = website
        self.browser = browser
        self.status = "Not opened"
        self.recoveries = 0
        self.recovery_timer = QTimer(self)
        self.recovery_timer.setSingleShot(True)
        self.recovery_timer.timeout.connect(lambda: self.browser.reload())
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(45000)
        self.timer.timeout.connect(self.timeout)
        # Independent unauthenticated public-origin reachability. No browser cookies,
        # private endpoints, chart DOM or vendor market-data requests are inspected.
        self.network = QNetworkAccessManager(self)
        self.probe: QNetworkReply | None = None
        self.probe_timer = QTimer(self)
        self.probe_timer.setInterval(60000)
        self.probe_timer.timeout.connect(self.check_connection)
        self.probe_timeout = QTimer(self)
        self.probe_timeout.setSingleShot(True)
        self.probe_timeout.setInterval(15000)
        self.probe_timeout.timeout.connect(self.abort_probe)
        self.reachability = ""
        browser.loadStarted.connect(self.started)
        browser.page().loadingChanged.connect(self.loading)
        browser.page().renderProcessTerminated.connect(self.crashed)

    def update(self, text: str) -> None:
        self.status = text
        self.changed.emit(text + (" · " + self.reachability if self.reachability else ""))

    def started(self) -> None:
        self.timer.start()
        if not self.probe_timer.isActive():
            self.probe_timer.start()
            self.check_connection()
        self.update("Loading original website…")
        record(self.website, "load_started")

    def loading(self, info) -> None:
        if info.status().name == "LoadSucceededStatus":
            self.timer.stop()
            self.recovery_timer.stop()
            self.recoveries = 0
            self.update("Website loaded · sign-in and market feed are managed by the vendor")
            record(self.website, "load_succeeded")
        elif info.status().name == "LoadFailedStatus":
            self.timer.stop()
            code = info.errorCode()
            # An aborted load (-3) may be a redirect/new navigation or a user reload.
            if code != -3:
                self.update(f"Website load failed ({code}) · reload or open in browser")
                record(self.website, "load_failed", code)
                self.schedule_recovery()
        elif info.status().name == "LoadStoppedStatus" and not self.timer.isActive():
            record(self.website, "load_stopped")

    def timeout(self) -> None:
        self.browser.stop()
        self.update("Website load timed out after 45 seconds · reload or open in browser")
        record(self.website, "load_timeout")
        self.schedule_recovery()

    def crashed(self, status, code: int) -> None:
        self.timer.stop()
        record(self.website, "renderer_terminated", code)
        self.update("Browser renderer stopped · recovering original website…")
        self.schedule_recovery()

    def schedule_recovery(self):
        if self.recovery_timer.isActive():
            return
        self.recoveries += 1
        delay = min(60000, 1000 * 2 ** min(self.recoveries-1, 6))
        self.recovery_timer.start(delay)
        self.update(f"Original website unavailable · automatic reload in {delay//1000} seconds")

    def check_connection(self) -> None:
        if self.probe is not None:
            return
        request = QNetworkRequest(QUrl("https://" + self.website.domain + "/"))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        self.probe = self.network.head(request)
        self.probe.finished.connect(self.probe_finished)
        self.probe_timeout.start()

    def abort_probe(self) -> None:
        if self.probe:
            self.probe.abort()

    def probe_finished(self) -> None:
        reply = self.probe
        if reply is None:
            return
        self.probe = None
        self.probe_timeout.stop()
        code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if code:
            self.reachability = public_probe_status(int(code))
            record(self.website, "public_reachability", int(code))
        else:
            self.reachability = "Public HTTPS connection unavailable"
            record(self.website, "public_connection_failed", reply.error().value)
        reply.deleteLater()
        self.update(self.status)

    def shutdown(self) -> None:
        self.timer.stop()
        self.recovery_timer.stop()
        self.probe_timer.stop()
        self.probe_timeout.stop()
        if self.probe:
            self.probe.finished.disconnect(self.probe_finished)
            self.probe.abort()
            self.probe.deleteLater()
            self.probe = None


def public_probe_status(code: int) -> str:
    """Anonymous HEAD reachability is independent of session and market-feed health."""
    if 300 <= code < 400:
        return f"Public HTTPS reachable · redirect response {code} · browser session checked separately"
    if code == 405:
        return "Public HTTPS reachable · HEAD probe unsupported (405) · browser session checked separately"
    if code in {401, 403}:
        return f"Public HTTPS reachable · anonymous probe restricted ({code}) · browser session checked separately"
    if code >= 500:
        return f"Public HTTPS server error ({code}) · browser session checked separately"
    return f"Public HTTPS response {code} · browser session and market feed checked separately"


class VendorPage(QWebEnginePage):
    def __init__(self, profile: QWebEngineProfile, workspace: "OriginalWebsiteView", parent):
        super().__init__(profile, parent)
        self.workspace = workspace
        settings = self.settings()
        enabled = (
            "JavascriptEnabled", "JavascriptCanOpenWindows", "WebGLEnabled",
            "Accelerated2dCanvasEnabled", "ReadingFromCanvasEnabled", "LocalStorageEnabled",
            "FullScreenSupportEnabled", "PdfViewerEnabled",
        )
        disabled = (
            "AllowRunningInsecureContent", "LocalContentCanAccessFileUrls",
            "LocalContentCanAccessRemoteUrls", "NavigateOnDropEnabled", "ForceDarkMode",
            "JavascriptCanAccessClipboard", "JavascriptCanPaste",
        )
        for name in enabled:
            settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, name), True)
        for name in disabled:
            settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, name), False)
        self.certificateError.connect(self.reject_certificate)
        self.permissionRequested.connect(workspace.authentication.permission)
        self.fileSystemAccessRequested.connect(workspace.authentication.filesystem)
        self.fullScreenRequested.connect(workspace.fullscreen_request)
        self.newWindowRequested.connect(workspace.popup)

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        return self.workspace.navigation.accepts(url, is_main_frame)

    def javaScriptConsoleMessage(self, level, message, line, source):
        pass  # Vendor console messages can contain account information or tokens.

    def reject_certificate(self, error) -> None:
        error.rejectCertificate()
        self.workspace.message("TLS certificate validation failed · connection refused.")
        record(self.workspace.website, "tls_rejected")

    def chooseFiles(self, mode, old_files, accepted_mime_types):
        # The normal native chooser requires a direct user selection; no default private paths.
        result, _ = QFileDialog.getOpenFileNames(self.workspace, "Select files for this website")
        return result if mode == QWebEnginePage.FileSelectionMode.FileSelectOpenMultiple else result[:1]


class OriginalWebsiteView(QWidget):
    def __init__(self, website: Website, root: Path, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("vendorWorkspace")
        self.setStyleSheet(STYLE)
        self.website = website
        self.closing = False
        self.opened = False
        self.popups: list[QDialog] = []
        self.downloads: list = []
        self.fullscreen_dialog: QDialog | None = None
        self.authentication = WebsiteAuthenticationManager(self)
        self.navigation = WebsiteNavigationController(website, self)
        self.profile = PersistentBrowserProfile(website, root, self)
        layout = QVBoxLayout(self)
        self.content_layout = layout
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(8, 6, 8, 6)
        toolbar.setSpacing(6)
        label = QLabel(website.name + " · original website")
        toolbar.addWidget(label)
        toolbar.addStretch()
        self.browser = QWebEngineView(self)
        self.browser.setPage(VendorPage(self.profile, self, self.browser))
        for name, action in (
            ("Back", self.browser.back), ("Reload", self.reload),
            ("Open in browser", self.open_external), ("Fullscreen", self.fullscreen),
        ):
            button = QPushButton(name)
            button.setAccessibleName(f"{name} {website.name}")
            button.clicked.connect(action)
            toolbar.addWidget(button)
        if website.key == "tradfye":
            button = QPushButton("Private code entry")
            button.clicked.connect(self.authentication.private_entry)
            toolbar.addWidget(button)
        layout.addLayout(toolbar)
        self.status = QLabel("Loading original website…")
        self.status.setWordWrap(True)
        self.status.setContentsMargins(10, 4, 10, 6)
        self.status.setAccessibleName(website.name + " connection status")
        layout.addWidget(self.status)
        layout.addWidget(self.browser, 1)
        self.monitor = WebsiteConnectionMonitor(website, self.browser, self)
        self.monitor.changed.connect(self.message)
        self.profile.downloadRequested.connect(self.download)
        self.fullscreen_shortcut = QShortcut(QKeySequence("F11"), self.browser)
        self.fullscreen_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.fullscreen_shortcut.activated.connect(self.fullscreen)
        self.hide()

    def ensure_open(self) -> None:
        if not self.opened:
            self.opened = True
            self.browser.setUrl(QUrl(self.website.home))

    def message(self, text: str) -> None:
        self.status.setText(text)

    def reload(self) -> None:
        self.monitor.recoveries = 0
        self.ensure_open()
        self.browser.reload()

    def open_external(self) -> None:
        # Home only: no token-bearing redirects or cookie export to another browser.
        QDesktopServices.openUrl(QUrl(self.website.home))
        self.message("Opened the original website in your browser · sign in there separately")

    def fullscreen_request(self, request) -> None:
        host = public_https_host(request.origin().toString())
        if not host or not vendor_host(self.website, host):
            request.reject()
            return
        request.accept()
        self.fullscreen() if request.toggleOn() else self.exit_fullscreen()

    def fullscreen(self) -> None:
        if self.fullscreen_dialog:
            self.exit_fullscreen()
            return
        dialog = QDialog(self.window())
        dialog.setWindowTitle(self.website.name + " · Fullscreen")
        dialog.setStyleSheet(STYLE)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        button = QPushButton("Exit fullscreen · Esc / F11")
        button.clicked.connect(self.exit_fullscreen)
        layout.addWidget(button)
        self.content_layout.removeWidget(self.browser)
        layout.addWidget(self.browser, 1)
        # Reparenting a visible QWidget into a new window hides it until show().
        # Keep the same page/profile and restore its visibility in the new host.
        self.browser.show()
        screen = self.window().screen()
        if screen:
            dialog.setGeometry(screen.availableGeometry())
        self.fullscreen_dialog = dialog
        dialog.finished.connect(self.restore_browser)
        shortcut = QShortcut(QKeySequence("Esc"), dialog)
        shortcut.activated.connect(self.exit_fullscreen)
        dialog.showFullScreen()
        self.browser.setFocus()

    def exit_fullscreen(self) -> None:
        if self.fullscreen_dialog:
            self.browser.page().triggerAction(QWebEnginePage.WebAction.ExitFullScreen)
            self.fullscreen_dialog.close()

    def restore_browser(self) -> None:
        dialog = self.fullscreen_dialog
        self.fullscreen_dialog = None
        self.content_layout.addWidget(self.browser, 1)
        self.browser.show()
        if dialog:
            dialog.deleteLater()

    def popup(self, request) -> None:
        if self.closing or len(self.popups) >= 4:
            self.message("Popup limit reached · close an existing website window")
            return
        kind = navigation_kind(self.website, request.requestedUrl().toString())
        if kind not in ("vendor", "authentication"):
            self.message("Popup blocked · use the original vendor's HTTPS navigation")
            return
        if not request.isUserInitiated():
            answer = QMessageBox.question(
                self, "Website popup", f"Allow a window requested by {self.website.name}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        dialog = QDialog(self.window())
        dialog.setWindowTitle(self.website.name + " · Website window")
        dialog.resize(1000, 760)
        layout = QVBoxLayout(dialog)
        view = QWebEngineView(dialog)
        page = VendorPage(self.profile, self, view)
        view.setPage(page)
        page.windowCloseRequested.connect(dialog.close)
        layout.addWidget(view)
        self.popups.append(dialog)
        def closed():
            self.popups.remove(dialog)
            dialog.deleteLater()
        dialog.finished.connect(closed)
        request.openIn(page)
        dialog.show()

    def download(self, request) -> None:
        host = public_https_host(request.url().toString())
        page = request.page()
        source_host = public_https_host(page.url().toString()) if page else None
        # Blob downloads are permitted only from a vendor page, following a save dialog.
        if not source_host or not vendor_host(self.website, source_host):
            request.cancel()
            return
        if not host and request.url().scheme() != "blob":
            request.cancel()
            return
        name = Path(request.suggestedFileName().replace("\\", "/")).name or "download"
        target, _ = QFileDialog.getSaveFileName(self, "Save website download", name)
        if not target:
            request.cancel()
            return
        path = Path(target)
        request.setDownloadDirectory(str(path.parent))
        request.setDownloadFileName(path.name)
        self.downloads.append(request)
        def changed():
            state = request.state().name
            if state in ("DownloadCompleted", "DownloadCancelled", "DownloadInterrupted"):
                if request in self.downloads:
                    self.downloads.remove(request)
                self.message("Download " + state.removeprefix("Download").lower())
                record(self.website, "download_finished", request.interruptReason().value)
        request.stateChanged.connect(changed)
        request.accept()

    def prepare_shutdown(self) -> None:
        self.closing = True
        self.monitor.shutdown()
        self.exit_fullscreen()
        for popup in list(self.popups):
            popup.close()
        for download in list(self.downloads):
            download.cancel()
        self.browser.stop()
        self.hide()
        self.browser.deleteLater()


class HeatChartingView(OriginalWebsiteView):
    def __init__(self, root: Path, parent: QWidget):
        super().__init__(WEBSITES["heatcharting"], root, parent)


class TradfyeView(OriginalWebsiteView):
    def __init__(self, root: Path, parent: QWidget):
        super().__init__(WEBSITES["tradfye"], root, parent)


class WorkspaceBridge(QObject):
    def __init__(self, controller: "InstitutionalWebsiteWorkspaces"):
        super().__init__(controller)
        self.controller = controller

    @Slot(str, float, float, float, float, bool)
    def reportWorkspace(self, key, x, y, width, height, visible):
        self.controller.report(key, x, y, width, height, visible)


class InstitutionalWebsiteWorkspaces(QObject):
    def __init__(self, dashboard: QWebEngineView, root: Path, observation_sink=None, observation_config=None):
        super().__init__(dashboard)
        self.dashboard = dashboard
        self.root = root
        self.views: dict[str, OriginalWebsiteView] = {}
        self.error_views: dict[str, QWidget] = {}
        self.observer = BrowserObservationEngine(self.views, observation_sink, observation_config, self) if observation_sink else None
        self.closed = False
        self.active = ""
        self.channel = QWebChannel(dashboard.page())
        self.bridge = WorkspaceBridge(self)
        self.channel.registerObject("vendorWorkspace", self.bridge)
        dashboard.page().setWebChannel(self.channel)
        source = QFile(":/qtwebchannel/qwebchannel.js")
        if not source.open(QIODevice.OpenModeFlag.ReadOnly):
            raise RuntimeError("Qt WebChannel runtime is unavailable")
        bootstrap = bytes(source.readAll().data()).decode("utf-8")
        source.close()
        script = QWebEngineScript()
        script.setName("owned-dashboard-vendor-workspace")
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setRunsOnSubFrames(False)
        script.setSourceCode(
            f"if (location.origin === '{DASHBOARD_ORIGIN}') {{\n" + bootstrap +
            "\nnew QWebChannel(qt.webChannelTransport, function(channel) {"
            "window.desktopVendorBridge = channel.objects.vendorWorkspace;"
            "window.dispatchEvent(new Event('desktop-vendor-ready'));});\n}"
        )
        dashboard.page().scripts().insert(script)
        dashboard.loadStarted.connect(self.hide_all)
        self.observation_start_timer = QTimer(self)
        self.observation_start_timer.timeout.connect(self.ensure_observation_sources)
        if self.observer:
            self.observation_start_timer.start(1000)

    def _ensure_view(self, key):
        if key not in self.views and key not in self.error_views:
            try:
                cls = HeatChartingView if key == "heatcharting" else TradfyeView
                self.views[key] = cls(self.root, self.dashboard)
            except Exception:
                record(WEBSITES[key], "profile_unavailable")
                error = QWidget(self.dashboard)
                error.setStyleSheet(STYLE)
                layout = QVBoxLayout(error)
                message = QLabel("The protected browser session could not be opened.\n"
                                 "Close other instances or open the original website in your browser.")
                message.setWordWrap(True)
                layout.addWidget(message)
                button = QPushButton("Open original website in browser")
                button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(WEBSITES[key].home)))
                layout.addWidget(button)
                self.error_views[key] = error
        return self.views.get(key) or self.error_views[key]

    def ensure_observation_sources(self) -> None:
        if self.closed or not self.observer or not is_dashboard_url(self.dashboard.url().toString()):
            return
        try:
            if not self.observer._config().get("enabled", True):
                return
        except Exception as error:
            LOG.error("VISUAL_CAPTURE_CONFIG_FAILED type=%s", type(error).__name__)
            return
        for key in WEBSITES:
            self._ensure_view(key)
            if key in self.views:
                if not self.views[key].isVisible() and self.views[key].size() != self.dashboard.size():
                    self.views[key].resize(self.dashboard.size())
                    layout = self.views[key].layout()
                    if layout is not None:
                        layout.activate()
                if not self.views[key].opened:
                    self.views[key].ensure_open()
            elif self.observer:
                self.observer._health(key, "ERROR", "SESSION_PROFILE_UNAVAILABLE")

    def hide_all(self) -> None:
        self.active = ""
        for view in self.views.values():
            view.exit_fullscreen()
            view.hide()
        for error_view in self.error_views.values():
            error_view.hide()

    def report(self, key, x, y, width, height, visible) -> None:
        if self.closed or not is_dashboard_url(self.dashboard.url().toString()):
            return
        if key not in WEBSITES or not visible:
            if not key or self.active == key:
                self.hide_all()
            return
        if not all(math.isfinite(v) for v in (x, y, width, height)):
            return
        # Coordinates are CSS pixels; browser zoom must be accounted for in Qt logical pixels.
        zoom = self.dashboard.zoomFactor()
        rect = QRect(round(x * zoom), round(y * zoom), round(width * zoom), round(height * zoom))
        bounds = self.dashboard.rect()
        if rect.width() < 100 or rect.height() < 100 or not bounds.contains(rect):
            self.hide_all()
            return
        if self.active != key:
            self.hide_all()
        self.active = key
        view = self._ensure_view(key)
        view.setGeometry(rect)
        view.show()
        view.raise_()
        if key in self.views:
            self.views[key].ensure_open()

    def shutdown(self) -> list[str]:
        if self.closed:
            return []
        self.closed = True
        self.observation_start_timer.stop()
        if self.observer:
            self.observer.shutdown()
        self.hide_all()
        self.channel.deregisterObject(self.bridge)
        for view in self.views.values():
            view.prepare_shutdown()
        # Qt requires pages to be destroyed before their profile is released/flushed.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        profiles = []
        for view in self.views.values():
            profile = view.profile
            profiles.append((view.website, profile.session, profile.lock, profile.log_handler))
            profile.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        # Chromium's storage worker can finish an atomic file replacement after
        # QObject destruction. Keep Qt dispatching before archiving closed storage.
        flush_loop = QEventLoop()
        QTimer.singleShot(1000, flush_loop.quit)
        flush_loop.exec()
        errors = []
        for website, session, lock, handler in profiles:
            try:
                session.seal()
                record(website, "session_sealed")
            except Exception:
                errors.append(website.name)
                record(website, "session_seal_failed")
            finally:
                lock.unlock()
                LOG.getChild(website.key).removeHandler(handler)
                handler.close()
        return errors


class DashboardPage(QWebEnginePage):
    """Keep the geometry bridge on the exact local application origin."""

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        return is_dashboard_url(url.toString()) or url.toString() == "about:blank"
