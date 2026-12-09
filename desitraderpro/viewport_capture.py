"""Bounded Windows Graphics Capture for the application's own rendered window.

Only a requested browser rectangle is returned to the analysis worker. A single
latest native frame is retained in memory; no screenshot files are recorded.
"""
import ctypes
import threading
import time
from ctypes import wintypes

import numpy as np


class ViewportCapture:
    def __init__(self, hwnd):
        from windows_capture import WindowsCapture

        self.hwnd = int(hwnd)
        self.lock = threading.Lock()
        self.latest = None
        self.closed = False
        self.error = None
        self.capture = WindowsCapture(window_hwnd=self.hwnd, cursor_capture=False,
                                      minimum_update_interval=500)

        @self.capture.event
        def on_frame_arrived(frame, control):
            if self.closed:
                control.stop()
                return
            if frame.width * frame.height > 3840 * 2160:
                self.error = 'WINDOW_CAPTURE_DIMENSIONS_EXCEEDED'
                with self.lock:
                    self.latest = None
                return
            with self.lock:
                self.latest = (frame.frame_buffer.copy(), int(time.time()*1000))

        @self.capture.event
        def on_closed():
            self.closed = True
            self.error = 'WINDOW_CAPTURE_CLOSED'

        self.control = self.capture.start_free_threaded()

    def region(self, x, y, width, height, now_ms=None):
        """Read one physical-pixel client rectangle, preserving its frame timestamp."""
        now = int(time.time()*1000) if now_ms is None else now_ms
        with self.lock:
            current = self.latest
        if current is None or self.closed or not 0 <= now-current[1] <= 3000:
            return None
        pixels, captured = current
        origin = wintypes.POINT(0, 0)
        rect = wintypes.RECT()
        user32 = ctypes.windll.user32
        if not user32.ClientToScreen(wintypes.HWND(self.hwnd), ctypes.byref(origin)):
            return None
        # CaptureItem uses the visible extended frame, excluding invisible resize margins.
        status = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(self.hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect))
        if status != 0:
            return None
        if (rect.right-rect.left, rect.bottom-rect.top) != (pixels.shape[1], pixels.shape[0]):
            # A move/resize may precede the next frame; never crop with old geometry.
            return None
        left, top = origin.x-rect.left+int(x), origin.y-rect.top+int(y)
        right, bottom = left+int(width), top+int(height)
        if not (0 <= left < right <= pixels.shape[1] and 0 <= top < bottom <= pixels.shape[0]):
            return None
        return np.ascontiguousarray(pixels[top:bottom, left:right]), captured

    def close(self):
        self.closed = True
        self.control.stop()
        with self.lock:
            self.latest = None
