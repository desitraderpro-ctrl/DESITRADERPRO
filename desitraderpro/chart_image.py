"""Bounded candle morphology from the existing viewport, never a remote chart.

Only an identified DOM chart pane is processed. Conventional saturated green
and red candle bodies/wicks are recognized; unknown themes return no evidence.
Prices require at least three consistent OCR price-axis ticks in that same pane.
No candle times, EMA line identities or exchange volume are inferred from pixels.
"""
import hashlib
import json
import re
from statistics import median
from typing import Any

import numpy as np
from PySide6.QtGui import QImage


def _runs(values):
    indices = np.flatnonzero(values)
    return np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1) if len(indices) else []


def _component_candles(masks, left, y0, y1):
    """Separate candle components from intersecting lines and text annotations.

    A regular horizontal lattice and several narrow central wicks are required.
    Rectangular heatmap cells alone cannot establish candle evidence.
    """
    try:
        import cv2
    except ImportError:
        return []
    candidates = []
    for side, mask in zip(('BUY', 'SELL'), masks):
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
        for label, (x, y, width, height, area) in enumerate(stats[1:], 1):
            if not (2 <= width <= 28 and 4 <= height <= 100 and area >= 10):
                continue
            if y <= 1 or y+height >= y1-y0-2:
                continue
            stripe = labels[y:y+height, x:x+width] == label
            bodies = [run for run in _runs(np.sum(stripe, axis=1) >= max(2, width*.65))
                      if len(run) >= 3]
            if len(bodies) != 1 or np.any(np.sum(stripe, axis=1) == 0):
                continue
            body = bodies[0]
            if np.mean(stripe[body]) < .9:
                continue
            tails = stripe.copy()
            tails[body[0]:body[-1]+1] = False
            columns = np.flatnonzero(np.any(tails, axis=0))
            if len(columns) and (len(columns) > max(2, width*.5) or
                                 abs(float(np.mean(columns))-(width-1)/2) > 1.5):
                continue
            opening, closing = (y+body[-1]+y0, y+body[0]+y0) if side == 'BUY' else (
                y+body[0]+y0, y+body[-1]+y0)
            candidates.append((x+(width-1)/2+left, int(width), int(opening), int(closing),
                               int(y+y0), int(y+height-1+y0), side,
                               height-len(body) >= 2))
    if len(candidates) < 6:
        return []
    typical = median(row[1] for row in candidates)
    rows = sorted(row for row in candidates if typical*.65 <= row[1] <= typical*1.6)
    gaps = [b[0]-a[0] for a, b in zip(rows, rows[1:]) if b[0]-a[0] > typical]
    if not gaps:
        return []
    step = median(sorted(gaps)[:max(3, len(gaps)*2//3)])
    if step <= typical:
        return []
    best: list[tuple] = []
    for start in range(len(rows)):
        sequence = [rows[start]]
        for row in rows[start+1:]:
            gap = row[0]-sequence[-1][0]
            multiple = round(gap/step)
            if multiple > 3:
                break
            if 1 <= multiple <= 3 and abs(gap-multiple*step) <= max(.75, step*.18):
                sequence.append(row)
        if len(sequence) > len(best) and sum(row[7] for row in sequence) >= max(3, len(sequence)*.25):
            best = sequence
    return [row[:7] for row in best] if len(best) >= 6 else []


def _axis(ocr, bounds):
    left, top, right, bottom = bounds
    ticks = []
    for line in ocr.get('lines', [])[:300]:
        for word in line.get('words', [])[:100]:
            box, text = word.get('bounds', {}), str(word.get('text', ''))
            if not all(isinstance(box.get(k), (int, float)) for k in ('x', 'y', 'width', 'height')):
                continue
            if not (right - min(90, (right-left)*.2) <= box['x'] < right and
                    top <= box['y'] and box['y'] + box['height'] <= bottom):
                continue
            if re.fullmatch(r'\d{1,6}(?:,\d{3})*\.\d{2,3}', text):
                ticks.append((box['y'] + box['height']/2, float(text.replace(',', ''))))
    ticks = sorted(set(ticks))
    if len(ticks) < 3 or len({price for _, price in ticks}) < 3:
        return None
    y, price = np.array(ticks).T
    if np.any(np.diff(y) < 8) or np.any(np.diff(price) >= 0):
        return None
    slope, intercept = np.polyfit(y, price, 1)
    if slope >= 0 or np.max(np.abs(price - (slope*y+intercept))) > max(.03, np.ptp(price)*.01):
        return None
    return float(slope), float(intercept)


def inspect_chart(png, ocr, context, scale_x, scale_y, captured_at_ms, screenshot_hash):
    image = QImage.fromData(png).convertToFormat(QImage.Format.Format_RGBA8888)
    if image.isNull() or image.width()*image.height() > 2400*2400:
        return None
    array = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(image.height(), image.bytesPerLine())
    rgb = array[:, :image.width()*4].reshape(image.height(), image.width(), 4)[:, :, :3].astype(np.int16)
    try:
        panes = json.loads(context.get('chart_panes', '[]'))
    except (ValueError, TypeError):
        return None
    matches = [pane for pane in panes if pane.get('timeframe') in ('M1', 'M3', 'M5', 'M15', 'M30', 'H1', '1m') and
               re.search(r'Gold Spot\s*/\s*U\.S\. Dollar', pane.get('header_text', ''), re.I)]
    if matches:
        order = ('M1', '1m', 'M3', 'M5', 'M15', 'M30', 'H1')
        selected = min(matches, key=lambda pane: order.index(pane['timeframe']))['timeframe']
        matches = [pane for pane in matches if pane['timeframe'] == selected]
    if len(matches) > 1:
        # Each identified M1 pane is inspected independently. A heatmap cannot
        # contribute pixels or axis labels to a neighbouring candle pane.
        fallback = None
        for pane in matches:
            scoped = context | {'chart_panes': json.dumps([pane])}
            result = inspect_chart(png, ocr, scoped, scale_x, scale_y, captured_at_ms, screenshot_hash)
            if result and result.get('candles'):
                return result
            fallback = fallback or result
        return fallback
    if not matches:
        return None
    pane = matches[0]
    b = pane.get('bounds', {})
    if not all(isinstance(b.get(k), (int, float)) for k in ('x', 'y', 'width', 'height')):
        return None
    left, top = int(b['x']*scale_x), int(b['y']*scale_y)
    right, bottom = left+int(b['width']*scale_x), top+int(b['height']*scale_y)
    if not (0 <= left < right <= image.width() and 0 <= top < bottom <= image.height()):
        return None
    # Ignore header controls, right axis and the bottom time/volume area.
    y0, y1 = top+min(40, int((bottom-top)*.08)), bottom-min(45, int((bottom-top)*.1))
    x1 = right-min(75, int((right-left)*.2))
    if x1-left < 100 or y1-y0 < 100:
        return None
    crop = rgb[y0:y1, left:x1]
    def unidentified():
        # Actual identified pane evidence survives unsupported candle morphology.
        # Hash only the plotting area, excluding price badges and countdowns.
        return {'screenshot_hash': screenshot_hash, 'captured_at_ms': captured_at_ms,
                'pane_id': str(pane.get('id', ''))[:80], 'timeframe': 'M1' if pane['timeframe'] == '1m' else pane['timeframe'], 'candles': [],
                'price_axis_verified': False, 'content_hash': hashlib.sha256(crop.tobytes()).hexdigest(),
                'quality_flags': ['ACTUAL_IDENTIFIED_CHART_PANE', 'CANDLE_MORPHOLOGY_UNAVAILABLE', 'VISUAL_ONLY_UNVERIFIED']}
    red, green, blue = crop[:, :, 0], crop[:, :, 1], crop[:, :, 2]
    masks = ((green > red+25) & (green > blue+10) & (green > 95),
             (red > green+35) & (red > blue+20) & (red > 95))
    found = []
    for side, mask in zip(('BUY', 'SELL'), masks):
        for run in _runs(np.sum(mask, axis=0) >= 3):
            width = len(run)
            if width < 3 or width > 28:
                continue
            stripe = mask[:, run]
            bodies = _runs(np.sum(stripe, axis=1) >= max(2, width*.65))
            bodies = [body for body in bodies if len(body) >= 3]
            if len(bodies) != 1:
                continue
            body = bodies[0]
            wick = np.flatnonzero(np.any(stripe, axis=1))
            if wick[0] <= 1 or wick[-1] >= y1-y0-2 or len(wick) > len(body)+60:
                continue
            high, low = int(wick[0])+y0, int(wick[-1])+y0
            opening, closing = (int(body[-1])+y0, int(body[0])+y0) if side == 'BUY' else (int(body[0])+y0, int(body[-1])+y0)
            found.append((float(np.mean(run))+left, width, opening, closing, high, low, side))
    found.sort()
    component_sequence = False
    if len(found) >= 6:
        typical = median(row[1] for row in found)
        found = [row for row in found if typical*.6 <= row[1] <= typical*1.6][-200:]
        spacing = [b[0]-a[0] for a, b in zip(found, found[1:])]
        step = median(spacing) if spacing else 0
        wick_count = sum(row[5]-row[4] >= abs(row[3]-row[2])+3 for row in found)
        if len(found) < 6 or wick_count < 3 or any(gap < max(typical, step*.4) or gap > step*2.5 for gap in spacing):
            found = []
    if len(found) < 6:
        found = _component_candles(masks, left, y0, y1)
        component_sequence = bool(found)
    if len(found) < 6:
        return unidentified()
    axis = _axis(ocr, (left, top, right, bottom))
    candles = []
    for x, _, opening, closing, high, low, side in found:
        row: dict[str, Any] = {'x': (x-left)/(right-left), 'open_y': (opening-top)/(bottom-top),
               'close_y': (closing-top)/(bottom-top), 'high_y': (high-top)/(bottom-top),
               'low_y': (low-top)/(bottom-top), 'side': side}
        if axis:
            for key, value in (('open', opening), ('close', closing), ('high', high), ('low', low)):
                row[key] = axis[0]*value+axis[1]
            if min(row[key] for key in ('open', 'close', 'high', 'low')) <= 0:
                return None
        candles.append(row)
    # Morphology changes, not a blinking timer or price badge, refresh this hash.
    digest = hashlib.sha256(json.dumps(candles, sort_keys=True).encode()).hexdigest()
    return {'screenshot_hash': screenshot_hash, 'captured_at_ms': captured_at_ms,
            'pane_id': str(pane.get('id', ''))[:80], 'timeframe': 'M1' if pane['timeframe'] == '1m' else pane['timeframe'], 'candles': candles,
            'price_axis_verified': bool(axis), 'content_hash': digest,
            'quality_flags': ['CONVENTIONAL_RED_GREEN_CANDLE_THEME', 'CANDLE_TIMES_UNVERIFIED'] +
            (['PARTIAL_CANDLE_SEQUENCE'] if component_sequence else []) +
            ([] if axis else ['PIXEL_PRICE_SCALE_UNAVAILABLE'])}


def read_chart_viewport(png, context, scale_x, scale_y, captured_at_ms, screenshot_hash):
    from .visual_ocr import read_viewport
    value = read_viewport(png)
    try:
        value['chart_image'] = inspect_chart(png, value, context, scale_x, scale_y,
                                            captured_at_ms, screenshot_hash)
    except Exception:
        # The OCR evidence survives a morphology failure; no candle is invented.
        value['chart_image'] = None
    return value
