"""Local dashboard page without external website workspaces or access bridges."""
from PySide6.QtWebEngineCore import QWebEnginePage

from .vendor_policy import is_dashboard_url


class DashboardPage(QWebEnginePage):
    def __init__(self, parent, terminal_origin=lambda: ''):
        super().__init__(parent)
        self.terminal_origin = terminal_origin

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        address = url.toString()
        origin = self.terminal_origin()
        return (is_dashboard_url(address) or address == 'about:blank'
                or (not is_main_frame and bool(origin) and address.startswith(origin + '/')))
