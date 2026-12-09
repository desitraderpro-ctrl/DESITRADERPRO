"""Native geometry/freshness contracts; no production chart or broker mutation."""
import ctypes
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from desitraderpro.viewport_capture import ViewportCapture


@pytest.fixture
def capture(monkeypatch):
    value = ViewportCapture.__new__(ViewportCapture)
    value.hwnd, value.closed = 123, False
    value.lock = threading.Lock()
    value.latest = (np.arange(20*30*4, dtype=np.uint8).reshape(20, 30, 4), 1000)
    value.control = Mock()
    def origin(hwnd, point):
        point._obj.x, point._obj.y = 102, 204
        return 1
    def bounds(hwnd, attr, rect, size):
        rect._obj.left, rect._obj.top = 100, 200
        rect._obj.right, rect._obj.bottom = 130, 220
        return 0
    monkeypatch.setattr(ctypes, 'windll', SimpleNamespace(
        user32=SimpleNamespace(ClientToScreen=origin),
        dwmapi=SimpleNamespace(DwmGetWindowAttribute=bounds)), raising=False)
    return value


def test_crop_uses_client_to_extended_frame_offset_and_original_timestamp(capture):
    pixels, stamp = capture.region(3, 2, 5, 6, now_ms=2000)
    np.testing.assert_array_equal(pixels, capture.latest[0][6:12, 5:10])
    assert pixels.flags['C_CONTIGUOUS'] and stamp == 1000


@pytest.mark.parametrize('rectangle', [(-10, 0, 4, 4), (20, 0, 20, 4), (0, 0, 0, 4)])
def test_capture_refuses_out_of_bounds_or_empty_rectangles(capture, rectangle):
    assert capture.region(*rectangle, now_ms=2000) is None


@pytest.mark.parametrize('stamp', [999, 4001])
def test_capture_rejects_future_or_stale_native_frames(capture, stamp):
    assert capture.region(0, 0, 5, 5, now_ms=stamp) is None


def test_capture_refuses_geometry_from_previous_window_size(capture):
    capture.latest = (np.zeros((21, 30, 4), dtype=np.uint8), 1000)
    assert capture.region(0, 0, 5, 5, now_ms=2000) is None


def test_capture_close_stops_worker_and_discards_pixels(capture):
    capture.close()
    capture.control.stop.assert_called_once()
    assert capture.latest is None and capture.closed
    assert capture.region(0, 0, 5, 5, now_ms=2000) is None
