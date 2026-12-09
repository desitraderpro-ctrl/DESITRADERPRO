"""Actual annotated vendor pixels and synthetic negative software fixtures."""
import hashlib
import json
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage, QPainter

from desitraderpro.chart_image import inspect_chart


def context(width=318, height=229):
    return {'chart_panes': json.dumps([{'id': 'fixture', 'timeframe': 'M5',
            'header_text': 'Gold Spot / U.S. Dollar 5m XAU',
            'bounds': {'x': 0, 'y': 0, 'width': width, 'height': height}}])}


def test_actual_annotated_m5_frame_retains_real_candle_geometry_without_prices():
    png = (Path(__file__).parent/'fixtures/annotated_m5_candles.png').read_bytes()
    result = inspect_chart(png, {}, context(), 1, 1, 1000, hashlib.sha256(png).hexdigest())
    assert result and len(result['candles']) >= 6
    assert result['timeframe'] == 'M5' and not result['price_axis_verified']
    assert 'PARTIAL_CANDLE_SEQUENCE' in result['quality_flags']
    assert all('open' not in c and c['high_y'] <= min(c['open_y'], c['close_y']) <=
               max(c['open_y'], c['close_y']) <= c['low_y'] for c in result['candles'])


def test_regular_red_green_heatmap_rectangles_are_not_candles():
    image = QImage(800, 600, QImage.Format.Format_RGBA8888)
    image.fill(QColor('#101820'))
    painter = QPainter(image)
    for index in range(10):
        painter.fillRect(50+index*45, 320-index*10, 8, 20, QColor('#20cc55'))
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, 'PNG')
    png = bytes(buffer.data())
    result = inspect_chart(png, {}, context(800, 600), 1, 1, 1000, hashlib.sha256(png).hexdigest())
    assert result and result['candles'] == []
    assert 'CANDLE_MORPHOLOGY_UNAVAILABLE' in result['quality_flags']
