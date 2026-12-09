"""Read visible facts and interpret them without pretending they are a feed."""
import hashlib
import json
import logging
import math
import re
import time
from datetime import datetime
from statistics import mean
from typing import Any

from .visual_models import TIMEFRAMES

log = logging.getLogger(__name__)
NUMBER = r'([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)'
LABELS = {
    'price': r'(?:last(?:\s+price)?|current\s+price|price)',
    'bid': r'bid(?:\s+price)?', 'ask': r'ask(?:\s+price)?',
    'support': r'support', 'resistance': r'resistance',
    'poc': r'(?:poc|point\s+of\s+control)', 'vah': r'(?:vah|value\s+area\s+high)',
    'val': r'(?:val|value\s+area\s+low)', 'hvn': r'hvn', 'lvn': r'lvn', 'vwap': r'vwap',
    'delta': r'(?:(?:bar\s+)?delta|Δ)',
    'cvd': r'(?:cvd|cum\s*Δ|cumulative\s+(?:volume\s+)?delta)',
    'buy_volume': r'buy\s+volume', 'sell_volume': r'sell\s+volume', 'volume': r'volume',
    'bid_liquidity': r'bid\s+liquidity', 'ask_liquidity': r'ask\s+liquidity',
    'buy_side_liquidity': r'buy[\s-]*side\s+liquidity',
    'sell_side_liquidity': r'sell[\s-]*side\s+liquidity',
    'liquidity_support': r'liquidity\s+support', 'liquidity_resistance': r'liquidity\s+resistance',
}
POSITIVE = set(LABELS) - {'delta', 'cvd', 'buy_volume', 'sell_volume', 'volume',
                         'bid_liquidity', 'ask_liquidity'}
DISPLAYED_QUANTITIES = {'delta', 'cvd', 'buy_volume', 'sell_volume', 'volume',
                        'bid_liquidity', 'ask_liquidity'}
DISPLAYED_SCALES = {'': 1, 'K': 1000, 'M': 1000000, 'B': 1000000000}
DISPLAYED_NUMBER = r'([-+]?)[ \t]*(\$?)[ \t]*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)[ \t]*((?:[KM]|B(?!TC\b))?)[ \t]*(BTC|USD)?'
HEAT_HEADER = (r'(?:^|\n)\s*(Gold Spot\s*/\s*U\.S\. Dollar)\s+'
               r'(1m|3m|5m|15m|30m|1h|4h|M1|M3|M5|M15|M30|H1|H4)\s+(XAU)(?=\s|$)')


def identity(value):
    return hashlib.sha256(repr(value).encode()).hexdigest()[:24]


def normalized_frame(text):
    mapping = {'1m': 'M1', '3m': 'M3', '5m': 'M5', '15m': 'M15', '30m': 'M30', '1h': 'H1', '4h': 'H4'}
    frames = {mapping.get(value.lower(), value.upper()) for value in
              re.findall(r'\b(?:1m|3m|5m|15m|30m|1h|4h|M1|M3|M5|M15|M30|H1|H4)\b', text, re.I)}
    return next(iter(frames)) if len(frames) == 1 else None


def displayed_quantity(match):
    sign, currency, number, suffix, unit = match.groups()[:5]
    return {'value': float(number.replace(',', '')) * DISPLAYED_SCALES[suffix.upper()]
                     * (-1 if sign == '-' else 1),
            'quantity_unit': 'USD' if currency else unit.upper() if unit else 'UNVERIFIED_DISPLAYED_UNIT',
            'display_scale': DISPLAYED_SCALES[suffix.upper()],
            'displayed_currency': 'USD' if currency else None,
            'exchange_execution_volume_verified': False,
            'kind': 'OBSERVED_DATA', 'quality': 'VISUAL_OBSERVATION'}


def tradfye_status(text):
    paused = re.search(r'(?:signals\s+paused[^\n]*|PAUSED\s*[—–-][^\n]*|order\s*book\s+resyncing[^\n]*|'
                       r'Syncing\s+order\s+book[^\n]*|SYNCING\s+lag\s*\d+\s*ms)', text, re.I)
    live = re.search(r'(?:^|\n)\s*LIVE(?:\s+lag\s*\d+\s*ms)?\s*(?=\n|$)', text, re.I)
    status = 'PAUSED' if paused else 'LIVE' if live else 'UNKNOWN'
    observed = paused or live
    return {'status': status, 'provenance': observed.group(0).strip()[:240] if observed else None,
            'quality': 'VISUAL_OBSERVATION'}


def tradfye_headline(text):
    """The observed candle headline has explicit BTC delta and currency CVD."""
    pattern = r'(?:^|\n)\s*1m\s+candle\s+Δ\s*' + DISPLAYED_NUMBER
    delta = re.search(pattern, text, re.I)
    if not delta or (delta.group(5) or '').upper() != 'BTC':
        return {}
    tail = text[delta.end():delta.end() + 180]
    cvd = re.match(r'\s+CVD\s*' + DISPLAYED_NUMBER, tail, re.I)
    fields = {'delta': displayed_quantity(delta)}
    fields['delta']['provenance'] = fields['delta']['display_text'] = delta.group(0).strip()
    fields['delta']['coverage'] = 'DISPLAYED_M1_CANDLE_HEADLINE'
    if cvd:
        fields['cvd'] = displayed_quantity(cvd)
        fields['cvd']['provenance'] = fields['cvd']['display_text'] = cvd.group(0).strip()
        fields['cvd']['coverage'] = 'DISPLAYED_CVD_HEADLINE_SESSION_RESET_UNVERIFIED'
        poc = re.match(r'\s*POC\s*' + NUMBER + r'(?![\w.,])', tail[cvd.end():], re.I)
        if poc:
            fields['poc'] = {'value': float(poc.group(1).replace(',', '')), 'provenance': poc.group(0).strip(),
                             'kind': 'OBSERVED_DATA', 'quality': 'VISUAL_OBSERVATION'}
    return fields


def tradfye_columns(text, unit):
    """Historical displayed columns retain time labels, never exchange timestamps."""
    columns = {}
    for label, name in ((r'Volume', 'volume'), (r'Delta\s*%', 'delta_percentage'),
                        (r'Delta', 'delta'), (r'Cum\s*Δ', 'cvd')):
        line = re.search(r'(?:^|\n)\s*' + label + r'[ \t]*:?[ \t]*([^\n]+)', text, re.I)
        if not line:
            continue
        matches = list(re.finditer(DISPLAYED_NUMBER + (r'%' if name == 'delta_percentage' else r'(?![\w.,%])'), line.group(1), re.I))
        if len(matches) < 2:
            continue
        values = []
        for match in matches[:12]:
            item = displayed_quantity(match)
            item.update(provenance=match.group(0).strip(), coverage='DISPLAYED_HISTORICAL_COLUMN_TIME_ALIGNMENT_UNVERIFIED')
            if name == 'delta_percentage':
                item['quantity_unit'] = 'PERCENT'
            elif item['quantity_unit'] == 'UNVERIFIED_DISPLAYED_UNIT' and unit in {'USD', 'BTC'}:
                item.update(quantity_unit=unit, unit_provenance='OBSERVED_SELECTED_FOOTPRINT_DISPLAY_UNIT')
            values.append(item)
        columns[name] = values
    if not columns:
        return None
    return {'columns': columns, 'displayed_time_labels': re.findall(r'\b(?:[01]\d|2[0-3]):[0-5]\d\b', text)[-12:],
            'source_timestamps_verified': False, 'exchange_execution_volume_verified': False,
            'quality': 'VISUAL_OBSERVATION', 'selected_display_unit': unit or 'UNVERIFIED_DISPLAYED_UNIT'}


def heatcharting_panes(observation):
    """Keep independent displayed bars and quantities scoped to their own panes."""
    context = observation.source_context
    if context.get('scope_status') == 'SINGLE_CHART_LEGEND' and 'chart_panes' not in context:
        return None
    try:
        raw = json.loads(context.get('chart_panes', '[]'))
    except (ValueError, TypeError):
        raw = []
    if not isinstance(raw, list):
        raw = []
    if not raw:
        header = context.get('chart_header_text') or observation.text
        matches = list(re.finditer(HEAT_HEADER, header, re.I))
        if len(matches) > 1:
            raw = [{'id': 'pane-' + str(index + 1),
                    'header_text': header[match.start():matches[index + 1].start() if index + 1 < len(matches) else len(header)],
                    'text': header[match.start():matches[index + 1].start() if index + 1 < len(matches) else len(header)]}
                   for index, match in enumerate(matches[:6])]
    if not raw:
        return None
    panes, flags = [], []
    for index, pane in enumerate(raw[:6]):
        if not isinstance(pane, dict) or not isinstance(pane.get('header_text'), str):
            flags.append('INVALID_VISIBLE_PANE_CONTEXT')
            continue
        header = pane['header_text'][:2000]
        match = re.search(HEAT_HEADER, header, re.I)
        if not match:
            flags.append('PANE_INSTRUMENT_CONTEXT_UNOBSERVED')
            continue
        text = str(pane.get('text', header))[:2000]
        if observation.method == 'SCREENSHOT_OCR':
            # Identity comes from the captured visible legend; quantities come
            # only from OCR words geometrically scoped to this same screenshot.
            text = str(pane.get('ocr_text', ''))[:2000]
            if not text:
                flags.append('PANE_OCR_VALUES_UNAVAILABLE')
            header = text if re.search(HEAT_HEADER, text, re.I) else match.group(0).strip() + '\n' + text
        elif re.search(HEAT_HEADER, text, re.I):
            header = text
        scoped_context = {'scope_status': 'SINGLE_CHART_LEGEND', 'chart_header_text': header,
                          'route_kind': 'chart'}
        scoped = parse_visible(observation.model_copy(update={'text': text, 'source_context': scoped_context,
                               'selected_timeframes': [], 'instrument_labels': []}))
        pane_id = str(pane.get('id', 'pane-' + str(index + 1)))[:40]
        for item in scoped['fields'].values():
            item.update(pane_id=pane_id, timeframe=scoped['timeframe'])
        if observation.method == 'SCREENSHOT_OCR':
            badge = str(pane.get('axis_price_text', ''))
            matched = re.fullmatch(r'(\d{1,6}(?:,\d{3})*\.\d{2,3})\n00:[0-5]\d', badge)
            if matched and scoped['timeframe'] == 'M1':
                price = float(matched.group(1).replace(',', ''))
                if price > 0:
                    scoped['fields']['price'] = {'value': price, 'provenance': badge,
                        'kind': 'OBSERVED_DATA', 'quality': 'SCREENSHOT_OCR',
                        'coverage': 'VISIBLE_PRICE_AXIS_BADGE_WITH_CANDLE_COUNTDOWN',
                        'pane_id': pane_id, 'timeframe': 'M1', 'visually_estimated': False,
                        'exchange_quote_verified': False}
        panes.append({'id': pane_id, 'timeframe': scoped['timeframe'], 'instrument': scoped['instrument'],
                      'fields': scoped['fields'], 'quality_flags': scoped['quality_flags'],
                      'header_provenance': match.group(0).strip(), 'data_quality': 'VISUAL_OBSERVATION'})
    frames = sorted({pane['timeframe'] for pane in panes if pane['timeframe']})
    primary_frame = next((frame for frame in ('M1', 'M3', 'M5', 'M15', 'M30', 'H1') if frame in frames), None)
    primary = [pane for pane in panes if pane['timeframe'] == primary_frame]
    fields: dict[str, dict[str, Any]] = {}
    conflicts = set()
    for pane in primary:
        for name, item in pane['fields'].items():
            if name in fields and fields[name]['value'] != item['value']:
                conflicts.add(name)
            else:
                fields.setdefault(name, item)
    for name in conflicts:
        fields.pop(name, None)
        flags.append('AMBIGUOUS_PRIMARY_PANE_' + name.upper())
    if primary and context.get('quote_text'):
        quote_context = {'scope_status': 'SINGLE_CHART_LEGEND', 'route_kind': 'chart',
                         'chart_header_text': primary[0]['header_provenance'], 'quote_text': context['quote_text']}
        quoted = heatcharting_context(observation.model_copy(update={'text': '', 'source_context': quote_context}))
        fields.update(quoted.get('fields', {}))
        flags.extend(quoted.get('flags', []))
    flags += ['FOOTPRINT_CELLS_UNVERIFIED', 'DOM_DEPTH_UNVERIFIED']
    return {'instrument': 'XAUUSD' if panes else None, 'original_symbol': 'XAU' if panes else None,
            'instrument_description': 'Gold Spot / U.S. Dollar' if panes else None,
            'mapping_basis': 'OBSERVED_HEATCHARTING_XAU_GOLD_SPOT_US_DOLLAR_LEGEND' if panes else None,
            'timeframe': primary_frame, 'timeframes': frames, 'fields': fields, 'flags': flags,
            'panes': panes}


def heatcharting_context(observation):
    """Source schema observed in the live public chart legend and quote buttons.

    The exact displayed spot/USD description establishes a visual mapping for
    original ticker XAU. A bare XAU/Gold watchlist label establishes no mapping.
    Bar legend OHLC can be hovered history and is never promoted to a live quote.
    """
    context = observation.source_context
    panes = heatcharting_panes(observation)
    if panes is not None:
        return panes
    if context.get('scope_status') == 'AMBIGUOUS':
        return {'flags': ['AMBIGUOUS_SOURCE_CHART_CONTEXT']}
    header = context.get('chart_header_text') or observation.text
    matches = list(re.finditer(HEAT_HEADER, header, re.I))
    if len(matches) != 1:
        return {'flags': ['AMBIGUOUS_SOURCE_CHART_CONTEXT']} if matches else {}
    match = matches[0]
    scoped = header[match.start():match.start() + 1800]
    fields: dict[str, dict[str, Any]] = {}
    flags: list[str] = []
    for token, name in (('O', 'bar_open'), ('H', 'bar_high'), ('L', 'bar_low'), ('C', 'bar_close')):
        values = list(re.finditer(r'(?:^|\s)' + token + r'\s*(?::\s*)?' + NUMBER + r'(?![\w.,])', scoped))
        distinct = {float(value.group(1).replace(',', '')) for value in values}
        if len(distinct) == 1 and math.isfinite(next(iter(distinct))) and next(iter(distinct)) > 0:
            fields[name] = {'value': distinct.pop(), 'provenance': values[0].group(0).strip(),
                            'kind': 'OBSERVED_DATA', 'quality': 'VISUAL_OBSERVATION',
                            'coverage': 'DISPLAYED_BAR_LEGEND_POSSIBLY_HOVERED_NOT_LIVE_TICK'}
        elif len(distinct) > 1:
            flags.append('AMBIGUOUS_' + name.upper())
    if all(name in fields for name in ('bar_open', 'bar_high', 'bar_low', 'bar_close')):
        ohlc_values = {name: fields[name]['value'] for name in ('bar_open', 'bar_high', 'bar_low', 'bar_close')}
        if not (ohlc_values['bar_low'] <= min(ohlc_values['bar_open'], ohlc_values['bar_close']) <=
                max(ohlc_values['bar_open'], ohlc_values['bar_close']) <= ohlc_values['bar_high']):
            flags.append('INVALID_DISPLAYED_BAR_OHLC')
    volume = re.search(r'(?:^|\s)V\s+' + NUMBER + r'([KMB]?)(?![\w.,])', scoped, re.I)
    if volume:
        suffix = volume.group(2).upper()
        quantity = float(volume.group(1).replace(',', '')) * {'': 1, 'K': 1000, 'M': 1000000, 'B': 1000000000}[suffix]
        if math.isfinite(quantity) and quantity >= 0:
            fields['displayed_volume'] = {'value': quantity, 'provenance': volume.group(0).strip(),
                                          'display_text': volume.group(0).strip(), 'quantity_unit': 'UNVERIFIED_DISPLAYED_UNIT',
                                          'kind': 'OBSERVED_DATA', 'quality': 'VISUAL_OBSERVATION',
                                          'exchange_execution_volume_verified': False}
    indicator = re.search(r'\bVol\s*(\d+)\s+' + NUMBER + r'[ \t]*([KMB]?)(?![\w.,])(?![ \t]*%)', scoped, re.I)
    if indicator:
        quantity = float(indicator.group(2).replace(',', '')) * DISPLAYED_SCALES[indicator.group(3).upper()]
        if math.isfinite(quantity) and quantity >= 0:
            fields['displayed_volume_indicator'] = {'value': quantity, 'provenance': indicator.group(0).strip(),
                'display_text': indicator.group(0).strip(), 'displayed_parameter': int(indicator.group(1)),
                'quantity_unit': 'UNVERIFIED_DISPLAYED_UNIT', 'exchange_execution_volume_verified': False,
                'coverage': 'DISPLAYED_INDICATOR_FORMULA_UNVERIFIED',
                'kind': 'OBSERVED_DATA', 'quality': 'VISUAL_OBSERVATION'}
    quote_text = context.get('quote_text') or scoped
    quote_pattern = NUMBER + r'(?![\w.,])\s+SELL\s+' + NUMBER + r'(?![\w.,])\s+' + NUMBER + r'(?![\w.,])\s+BUY\b'
    quotes = list(re.finditer(quote_pattern, quote_text, re.I))
    quote_values = {(float(value.group(1).replace(',', '')), float(value.group(2).replace(',', '')),
                     float(value.group(3).replace(',', ''))) for value in quotes}
    paired_quotes = []
    if not quotes and context.get('quote_text'):
        # The scoped two quote buttons may omit the separate spread label.
        paired_quotes = list(re.finditer(NUMBER + r'(?![\w.,])\s+SELL\s+' + NUMBER + r'(?![\w.,])\s+BUY\b', quote_text, re.I))
        paired_values = {(float(value.group(1).replace(',', '')), float(value.group(2).replace(',', ''))) for value in paired_quotes}
        if len(paired_values) == 1:
            bid, ask = paired_values.pop()
            quote_values = {(bid, ask - bid, ask)}
        elif len(paired_values) > 1:
            flags.append('AMBIGUOUS_SOURCE_QUOTE_BLOCK')
    if len(quote_values) == 1:
        bid, displayed_spread, ask = quote_values.pop()
        if all(math.isfinite(value) for value in (bid, displayed_spread, ask)) and 0 < bid <= ask and displayed_spread >= 0:
            controls = [('bid', bid), ('ask', ask)]
            if not paired_quotes:
                controls.append(('quote_control_value', displayed_spread))
            for name, value in controls:
                fields[name] = {'value': value, 'provenance': 'HeatCharting visible quote controls: ' + (quotes or paired_quotes)[0].group(0).strip()[:140],
                                'kind': 'OBSERVED_DATA', 'quality': 'VISUAL_OBSERVATION',
                                'quote_buttons_are_trade_signals': False}
            if not paired_quotes:
                fields['quote_control_value']['meaning'] = 'UNLABELLED_CONTROL_VALUE_NOT_VERIFIED_SPREAD_OR_CONTRACT_SPECIFICATION'
        else:
            flags.append('INVALID_SOURCE_QUOTE_BLOCK')
    elif len(quote_values) > 1:
        flags.append('AMBIGUOUS_SOURCE_QUOTE_BLOCK')
    return {'instrument': 'XAUUSD', 'original_symbol': match.group(3).upper(),
            'instrument_description': match.group(1).strip(),
            'mapping_basis': 'OBSERVED_HEATCHARTING_XAU_GOLD_SPOT_US_DOLLAR_LEGEND',
            'timeframe': normalized_frame(match.group(2)), 'fields': fields, 'flags': flags}


def parse_visible(observation):
    """Only explicitly labelled fields; axes, action buttons and clocks are not quotes."""
    text = observation.text
    fields: dict[str, dict[str, Any]] = {}
    flags: list[str] = []
    vendor_feed = tradfye_status(text) if observation.source == 'tradfye' else {'status': 'UNKNOWN'}
    if vendor_feed['status'] == 'PAUSED':
        flags.append('VENDOR_FEED_PAUSED_OR_RESYNCING')
    if observation.source_context.get('frame_status') == 'VISIBLE_FRAME_CONTENT_UNAVAILABLE':
        flags.append('VISIBLE_FRAME_CONTENT_UNAVAILABLE')
    labelled_symbols = re.findall(r'(?:^|[\n;|])\s*(?:instrument|symbol|chart)\s*[:=]\s*([A-Z][A-Z0-9/]{2,16})', text, re.I)
    symbols = {value.upper().replace('/', '') for value in observation.instrument_labels + labelled_symbols}
    paired_titles = re.findall(r'(?:^|[\n;])\s*(?:(?:chart|instrument|symbol)\s*[:=]\s*)?XAU\s*/?\s*USD\s*[·|:/-]\s*(M1|M3|M5|M15|M30|H1|H4)\b', text, re.I)
    # A ticker in a watchlist is not the instrument of the active chart.
    if not symbols and paired_titles:
        symbols.add('XAUUSD')
    instrument = next(iter(symbols)) if symbols in ({'XAUUSD'}, {'BTCUSDT'}) else None
    if not instrument:
        flags.append('INSTRUMENT_UNOBSERVED' if not symbols else 'INSTRUMENT_CONTEXT_UNSUPPORTED_OR_AMBIGUOUS')
    frames = {value.upper() for value in observation.selected_timeframes if value.upper() in TIMEFRAMES}
    frames.update(value.upper() for value in re.findall(r'(?:timeframe|interval)\s*[:=]\s*(M1|M3|M5|M15|M30|H1|H4)\b', text, re.I))
    frames.update(value.upper() for value in paired_titles)
    timeframe = next(iter(frames)) if len(frames) == 1 else None
    if timeframe is None:
        flags.append('TIMEFRAME_UNOBSERVED')
    for name, label in LABELS.items():
        # A line begins with its label. This avoids matching volume inside buy-volume
        # and price inside a stop/target label or a chart axis.
        quantity = name in DISPLAYED_QUANTITIES
        numeric_pattern = DISPLAYED_NUMBER if quantity else NUMBER
        # A displayed percentage never supplies an absolute delta/quantity.
        separator = r'[ \t]*(?::|=|[ \t]+|\n|(?=[-+$\d]))\s*' if quantity else r'\s*(?::|=|\n)\s*'
        found = list(re.finditer(r'(?:^|[\n;|])\s*' + label + separator + numeric_pattern
                                 + r'(?![\w.,])(?![ \t]*%)(?![ \t]*/?[ \t]*[-+$]?\d)', text, re.I))
        values = {displayed_quantity(match)['value'] if quantity else float(match.group(1).replace(',', '')) for match in found}
        if quantity and len({displayed_quantity(match)['quantity_unit'] for match in found}) > 1:
            flags.append('AMBIGUOUS_' + name.upper() + '_UNITS')
            continue
        if len(values) > 1:
            flags.append('AMBIGUOUS_' + name.upper())
        elif values:
            value = values.pop()
            if not math.isfinite(value) or (name in POSITIVE and value <= 0):
                flags.append('INVALID_' + name.upper())
                continue
            fields[name] = {'value': value, 'provenance': found[0].group(0).strip()[:140],
                            'kind': 'OBSERVED_DATA', 'quality': 'VISUAL_OBSERVATION'}
            if quantity:
                fields[name].update(displayed_quantity(found[0]), display_text=found[0].group(0).strip()[:140])
                unit = observation.source_context.get('displayed_quantity_unit')
                if (name in {'delta', 'cvd', 'buy_volume', 'sell_volume', 'volume'}
                        and fields[name]['quantity_unit'] == 'UNVERIFIED_DISPLAYED_UNIT' and unit in {'USD', 'BTC'}):
                    fields[name].update(quantity_unit=unit, unit_provenance='OBSERVED_SELECTED_FOOTPRINT_DISPLAY_UNIT')
    if observation.source == 'tradfye':
        fields.update(tradfye_headline(text))
        if fields.get('delta') and fields.get('cvd') and fields['delta'].get('quantity_unit') != fields['cvd'].get('quantity_unit'):
            flags.append('INCOMPATIBLE_DISPLAYED_DELTA_CVD_UNITS')
        if re.search(r'Leaning\s+(?:buy|sell)\s*[—–-]\s*not\s+confirmed', text, re.I):
            flags.append('VENDOR_DECISION_UNCONFIRMED')
    signal = re.findall(r'(?:^|[\n;|])\s*(?:trading\s+)?signal\s*[:=]\s*(BUY|SELL|WAIT)\b', text, re.I)
    if len(set(value.upper() for value in signal)) == 1:
        fields['vendor_signal'] = {'value': signal[0].upper(), 'provenance': 'Visible labelled vendor signal',
                                   'kind': 'OBSERVED_DATA', 'quality': 'VISUAL_OBSERVATION'}
    for frame in TIMEFRAMES:
        matches = re.findall(r'(?:^|[\n;|])\s*' + frame + r'\s+(?:trend|bias)\s*[:=]\s*(bullish|bearish|up|down|neutral)\b', text, re.I)
        trend_values = {value.upper() for value in matches}
        if len(trend_values) == 1:
            trend_value = trend_values.pop()
            fields['trend_' + frame] = {'value': trend_value, 'provenance': frame + ' displayed trend: ' + trend_value,
                                        'kind': 'OBSERVED_DATA', 'quality': 'VISUAL_OBSERVATION'}
    original_symbol = next(iter(symbols)) if len(symbols) == 1 else None
    instrument_description = None
    mapping_basis = 'EXPLICIT_VISIBLE_' + instrument + '_CHART_CONTEXT' if instrument else None
    timeframe_context = {}
    if observation.source == 'tradfye':
        columns = tradfye_columns(text, observation.source_context.get('displayed_quantity_unit'))
        if columns:
            timeframe_context['displayed_footprint_columns'] = columns
            flags.append('DISPLAYED_FOOTPRINT_COLUMNS_NOT_VERIFIED_EXECUTIONS')
    if observation.source == 'heatcharting':
        scoped = heatcharting_context(observation)
        flags.extend(scoped.get('flags', []))
        if scoped.get('instrument') and (not symbols or symbols <= {'XAU', 'XAUUSD'}):
            instrument = scoped['instrument']
            original_symbol = scoped['original_symbol']
            instrument_description = scoped['instrument_description']
            mapping_basis = scoped['mapping_basis']
            timeframe = scoped['timeframe']
            timeframe_context['chart_timeframe'] = timeframe
            frames = set(scoped.get('timeframes', [timeframe] if timeframe else []))
            if scoped.get('panes'):
                timeframe_context['panes'] = scoped['panes']
            flags = [flag for flag in flags if flag not in {'INSTRUMENT_UNOBSERVED', 'INSTRUMENT_CONTEXT_UNSUPPORTED_OR_AMBIGUOUS', 'TIMEFRAME_UNOBSERVED'}]
            # The source legend's C may describe a hovered historical candle.
            # Only the adjacent actual quote block supplies the current reference.
            for reference_name in ('price', 'bid', 'ask', 'displayed_spread'):
                fields.pop(reference_name, None)
            if scoped.get('panes'):
                # Whole-viewport labels cannot identify which displayed bar or
                # timeframe supplied the quantity; only scoped pane facts survive.
                fields.clear()
            fields.update(scoped['fields'])
    elif observation.source == 'tradfye' and observation.source_context:
        context = observation.source_context
        market = context.get('selected_market_text', '').strip()
        if market:
            market = re.sub(r'[\s▾▿▼⌄]+$', '', market).strip()
            market_symbol = re.sub(r'^(?:instrument|symbol|market)\s*[:=]\s*', '', market, flags=re.I).upper().replace('/', '')
            if market_symbol in {'XAUUSD', 'BTCUSDT'} and symbols and symbols != {market_symbol}:
                instrument, original_symbol, mapping_basis = None, market.strip(), None
                fields.clear()
                flags.append('SELECTED_MARKET_UNSUPPORTED_OR_AMBIGUOUS')
            elif market_symbol in {'XAUUSD', 'BTCUSDT'}:
                instrument, original_symbol = market_symbol, market.strip()
                mapping_basis = 'OBSERVED_TRADFYE_SELECTED_' + market_symbol + '_MARKET'
                flags = [flag for flag in flags if flag not in {'INSTRUMENT_UNOBSERVED', 'INSTRUMENT_CONTEXT_UNSUPPORTED_OR_AMBIGUOUS'}]
            elif 'select market' in market.lower():
                instrument, original_symbol, mapping_basis = None, None, None
                flags.append('MARKET_NOT_SELECTED')
            else:
                instrument, original_symbol, mapping_basis = None, market.strip(), None
                flags.append('SELECTED_MARKET_UNSUPPORTED_OR_AMBIGUOUS')
        if context.get('shared_timeframe_text'):
            timeframe = normalized_frame(context['shared_timeframe_text'])
            timeframe_context['shared_timeframe'] = timeframe
            frames = {timeframe} if timeframe else set()
            flags = [flag for flag in flags if flag != 'TIMEFRAME_UNOBSERVED']
            if timeframe is None:
                flags.append('TIMEFRAME_CONTEXT_AMBIGUOUS')
    source_timestamp = None
    clock = re.search(r'(?:^|[\n;|])\s*(?:source|market)\s+(?:time|timestamp)\s*[:=]\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))', text, re.I)
    if clock:
        try:
            source_timestamp = int(datetime.fromisoformat(clock.group(1).replace('Z', '+00:00')).timestamp() * 1000)
        except ValueError:
            flags.append('SOURCE_TIMESTAMP_UNPARSEABLE')
    observed_price = fields.get('price') or fields.get('ask') or fields.get('bid')
    if not observed_price:
        flags.append('CURRENT_PRICE_UNOBSERVED')
    if fields.get('bid') and fields.get('ask') and fields['ask']['value'] < fields['bid']['value']:
        flags.append('CROSSED_DISPLAYED_QUOTE')
    return {'instrument': instrument, 'original_symbol': original_symbol,
            'instrument_description': instrument_description, 'mapping_basis': mapping_basis,
            'timeframe': timeframe, 'timeframes': sorted(frames), 'timeframe_context': timeframe_context,
            'fields': fields, 'observed_price': observed_price['value'] if observed_price else None,
            'observed_price_kind': 'LAST' if 'price' in fields else 'ASK' if 'ask' in fields else 'BID' if 'bid' in fields else None,
            'source_timestamp_ms': source_timestamp, 'quality_flags': flags, 'vendor_feed': vendor_feed}


def field(row, name):
    return row.get('fields', {}).get(name, {}).get('value') if row else None


def keys(row, *names):
    return [row['fields'][name]['evidence_key'] for name in names if name in row.get('fields', {})]


def result(available=False, approved=False, bias=None, reasons=None, details=None, evidence_keys=None):
    return {'available': available, 'approved': approved, 'bias': bias,
            'reasons': reasons or [], 'details': details or {}, 'evidence_keys': evidence_keys or []}


def primary(ctx):
    return next((ctx['observations'].get(source) for source in ('heatcharting', 'tradfye')
                 if ctx['fresh'].get(source) and ctx['observations'].get(source)), None)


def samples(ctx, source=None):
    if source is None:
        row = primary(ctx)
        source = row['source'] if row else 'heatcharting'
    return ctx['samples'].get(source, [])[-ctx['config'].minimum_samples:]


def direction(prices, minimum):
    if len(prices) < 3 or abs(prices[-1] - prices[0]) < minimum:
        return None
    diffs = [b - a for a, b in zip(prices, prices[1:])]
    if all(value >= 0 for value in diffs):
        return 'BUY'
    if all(value <= 0 for value in diffs):
        return 'SELL'
    return None


class VisualAgent:
    key = ''
    label = ''

    def __init__(self):
        self.processed = self.errors = 0
        self.last_success_ms = None
        self.latest = None

    def run(self, ctx, **kwargs):
        start = time.perf_counter()
        self.processed += 1
        try:
            row = self.evaluate(ctx, **kwargs)
            status = 'RUNNING' if row['available'] else 'WAITING'
            if row['available']:
                self.last_success_ms = ctx['now']
        except Exception as error:
            self.errors += 1
            log.error('VISUAL_AGENT_FAILED agent=%s type=%s', self.key, type(error).__name__)
            row = result(reasons=['VISUAL_AGENT_FAILED'], details={'error_type': type(error).__name__})
            status = 'ERROR'
        row.update(key=self.key, agent=self.key, label=self.label, status=status,
                   processed=self.processed, errors=self.errors, last_success_ms=self.last_success_ms,
                   duration_ms=(time.perf_counter() - start) * 1000,
                   observation_ids=[value['id'] for value in ctx['observations'].values()])
        self.latest = row
        return row

    def evaluate(self, ctx, **kwargs):
        raise NotImplementedError


class ObservationAgent(VisualAgent):
    def __init__(self, source):
        super().__init__()
        self.source = source
        self.key = source + '_visual'
        self.label = 'HeatCharting Observation' if source == 'heatcharting' else 'Tradfye Observation'

    def evaluate(self, ctx, **kwargs):
        row = ctx['observations'].get(self.source)
        if not row:
            return result(reasons=['NO_BROWSER_OBSERVATION'])
        fresh = ctx['fresh'].get(self.source, False)
        available = bool(fresh and row['instrument'] and row['observed_price'] is not None)
        return result(available, available, reasons=[] if available else ['MISSING_OR_STALE_VISIBLE_CONTEXT'],
                      details={'instrument': row['instrument'], 'timeframe': row['timeframe'],
                               'original_symbol': row.get('original_symbol'), 'instrument_description': row.get('instrument_description'),
                               'mapping_basis': row.get('mapping_basis'), 'timeframe_context': row.get('timeframe_context', {}),
                               'observed_price': row['observed_price'], 'method': row['method'],
                               'quality': 'VISUAL_OBSERVATION', 'source_clock_verified': False},
                      evidence_keys=[value['evidence_key'] for value in row['fields'].values()])


class StructureAgent(VisualAgent):
    key, label = 'visual_structure', 'Market Structure'

    def evaluate(self, ctx, **kwargs):
        row = primary(ctx)
        series = samples(ctx)
        if not row or len(series) < ctx['config'].minimum_samples:
            return result(reasons=['INSUFFICIENT_OBSERVED_PRICE_SAMPLES'])
        prices = [value['price'] for value in series]
        minimum = ctx['config'].minimum_price_move
        support, resistance = field(row, 'support'), field(row, 'resistance')
        bias = direction(prices, minimum)
        event = 'OBSERVED_SAMPLE_TREND'
        if resistance and max(prices[:-1]) <= resistance and prices[-1] > resistance + minimum:
            bias, event = 'BUY', 'BREAKOUT'
        elif support and min(prices[:-1]) >= support and prices[-1] < support - minimum:
            bias, event = 'SELL', 'BREAKDOWN'
        elif support and min(prices[:-1]) < support and prices[-1] > support + minimum:
            bias, event = 'BUY', 'POTENTIAL_SUPPORT_SWEEP_RECLAIM'
        elif resistance and max(prices[:-1]) > resistance and prices[-1] < resistance - minimum:
            bias, event = 'SELL', 'POTENTIAL_RESISTANCE_SWEEP_REJECTION'
        stop = support if bias == 'BUY' and support and support < prices[-1] else resistance if bias == 'SELL' and resistance and resistance > prices[-1] else min(prices[:-1]) if bias == 'BUY' else max(prices[:-1]) if bias == 'SELL' else None
        return result(True, bias is not None, bias, [] if bias else ['NO_DIRECTIONAL_PRICE_CONFIRMATION'],
                      {'type': 'AI_INTERPRETATION', 'coverage': 'OBSERVED_PRICE_SAMPLES_NOT_COMPLETE_CANDLES',
                       'event': event, 'support': support, 'resistance': resistance, 'structural_invalidation': stop,
                       'sample_prices': prices, 'sample_timestamps': [value['timestamp_ms'] for value in series]},
                      [value['evidence_key'] for value in series])


class LiquidityAgent(VisualAgent):
    key, label = 'visual_liquidity', 'Liquidity Analysis'

    def evaluate(self, ctx, **kwargs):
        row, series = primary(ctx), samples(ctx)
        if not row:
            return result(reasons=['NO_LIQUIDITY_OBSERVATION'])
        lower = field(row, 'liquidity_support') or field(row, 'sell_side_liquidity')
        upper = field(row, 'liquidity_resistance') or field(row, 'buy_side_liquidity')
        if lower is None and upper is None:
            return result(reasons=['VISIBLE_LIQUIDITY_LEVELS_UNAVAILABLE'],
                          details={'genuine_order_book': False, 'support_is_not_verified_liquidity': True})
        bias, event = None, 'DISPLAYED_LIQUIDITY_LEVEL'
        if len(series) >= 3:
            prior = [value['price'] for value in series[:-1]]
            price = series[-1]['price']
            move = ctx['config'].minimum_price_move
            if lower and min(prior) < lower and price > lower + move:
                bias, event = 'BUY', 'POTENTIAL_LIQUIDITY_SWEEP_RECLAIM'
            elif upper and max(prior) > upper and price < upper - move:
                bias, event = 'SELL', 'POTENTIAL_LIQUIDITY_SWEEP_REJECTION'
            elif lower and price > lower and min(prior) <= lower + move:
                bias, event = 'BUY', 'DISPLAYED_LIQUIDITY_SUPPORT_RESPONSE'
            elif upper and price < upper and max(prior) >= upper - move:
                bias, event = 'SELL', 'DISPLAYED_LIQUIDITY_RESISTANCE_RESPONSE'
        return result(True, bias is not None, bias, [] if bias else ['LIQUIDITY_PRICE_RESPONSE_UNCONFIRMED'],
                      {'type': 'AI_INTERPRETATION', 'event': event, 'lower_level': lower, 'upper_level': upper,
                       'genuine_order_book': False, 'executions_verified': False},
                      keys(row, 'liquidity_support', 'liquidity_resistance', 'sell_side_liquidity', 'buy_side_liquidity'))


class OrderFlowAgent(VisualAgent):
    key, label = 'visual_orderflow', 'Order Flow Analysis'

    def evaluate(self, ctx, **kwargs):
        row = primary(ctx)
        if not row:
            return result(reasons=['VISIBLE_ORDERFLOW_UNAVAILABLE'])
        delta, cvd = field(row, 'delta'), field(row, 'cvd')
        buy, sell = field(row, 'buy_volume'), field(row, 'sell_volume')
        units = {name: row['fields'].get(name, {}).get('quantity_unit') for name in ('delta', 'cvd', 'buy_volume', 'sell_volume')}
        if buy is not None and sell is not None and units['buy_volume'] != units['sell_volume']:
            return result(True, False, reasons=['INCOMPATIBLE_DISPLAYED_ORDERFLOW_UNITS'],
                          details={'delta': delta, 'cvd': cvd, 'quantity_units': units,
                                   'aggressor_side_verified': False, 'exchange_volume_verified': False})
        biases = []
        for value in (delta, cvd):
            if value is not None and value != 0:
                biases.append('BUY' if value > 0 else 'SELL')
        if buy is not None and sell is not None and buy != sell:
            biases.append('BUY' if buy > sell else 'SELL')
        available = any(value is not None for value in (delta, cvd, buy, sell))
        bias = biases[0] if biases and len(set(biases)) == 1 else None
        return result(available, bias is not None, bias,
                      ['CONFLICTING_DISPLAYED_ORDERFLOW'] if len(set(biases)) > 1 else [] if bias else ['DIRECTIONAL_ORDERFLOW_UNAVAILABLE'],
                      {'type': 'AI_INTERPRETATION', 'delta': delta, 'cvd': cvd,
                       'quantity_units': units, 'comparison': 'SEPARATE_DIRECTIONAL_SIGNS_ONLY_NO_NUMERICAL_SUM',
                       'buy_volume': buy, 'sell_volume': sell, 'quality': 'VISUAL_OBSERVATION',
                       'aggressor_side_verified': False, 'exchange_volume_verified': False},
                      keys(row, 'delta', 'cvd', 'buy_volume', 'sell_volume'))


class MomentumAgent(VisualAgent):
    key, label = 'visual_momentum', 'Momentum'

    def evaluate(self, ctx, **kwargs):
        series = samples(ctx)
        if len(series) < ctx['config'].minimum_samples:
            return result(reasons=['MOMENTUM_SAMPLE_COVERAGE_INSUFFICIENT'])
        prices = [value['price'] for value in series]
        elapsed = (series[-1]['timestamp_ms'] - series[0]['timestamp_ms']) / 1000
        bias = direction(prices, ctx['config'].minimum_price_move) if elapsed > 0 else None
        return result(True, bias is not None, bias, [] if bias else ['MOMENTUM_UNCONFIRMED'],
                      {'type': 'AI_INTERPRETATION', 'sample_change': prices[-1] - prices[0],
                       'price_units_per_second': (prices[-1] - prices[0]) / elapsed if elapsed > 0 else None,
                       'coverage': 'OBSERVED_PRICE_SAMPLES_NOT_COMPLETE_CANDLES'},
                      [value['evidence_key'] for value in series])


class VolatilityAgent(VisualAgent):
    key, label = 'visual_volatility', 'Volatility'

    def evaluate(self, ctx, **kwargs):
        series = samples(ctx)
        if len(series) < 3:
            return result(reasons=['VOLATILITY_SAMPLE_COVERAGE_INSUFFICIENT'])
        prices = [value['price'] for value in series]
        diffs = [abs(b - a) for a, b in zip(prices, prices[1:])]
        return result(True, True, details={'type': 'AI_INTERPRETATION', 'sample_range': max(prices) - min(prices),
                      'mean_sample_movement': mean(diffs), 'last_movement': diffs[-1],
                      'range_expanding': diffs[-1] > mean(diffs[:-1]) if len(diffs) > 1 else None,
                      'coverage': 'OBSERVED_PRICE_SAMPLES_NOT_COMPLETE_CANDLES'},
                      evidence_keys=[value['evidence_key'] for value in series])


class TrapAgent(VisualAgent):
    key, label = 'visual_trap', 'Trap Detection'

    def evaluate(self, ctx, **kwargs):
        row, series = primary(ctx), samples(ctx)
        if not row or len(series) < 3:
            return result(reasons=['TRAP_CONTEXT_UNAVAILABLE'])
        prices = [value['price'] for value in series]
        support, resistance = field(row, 'support'), field(row, 'resistance')
        bias, event = None, None
        if resistance and prices[0] < resistance and max(prices[1:-1]) > resistance and prices[-1] < resistance:
            bias, event = 'SELL', 'POTENTIAL_BULL_TRAP'
        if support and prices[0] > support and min(prices[1:-1]) < support and prices[-1] > support:
            bias, event = 'BUY', 'POTENTIAL_BEAR_TRAP'
        return result(support is not None or resistance is not None, bias is not None, bias,
                      details={'type': 'AI_INTERPRETATION', 'event': event, 'confirmed_execution_trap': False},
                      evidence_keys=[value['evidence_key'] for value in series])


class MultiTimeframeAgent(VisualAgent):
    key, label = 'visual_multitimeframe', 'Multi-Timeframe'

    def evaluate(self, ctx, **kwargs):
        row = primary(ctx)
        displayed = {frame: field(row, 'trend_' + frame) for frame in TIMEFRAMES}
        displayed = {frame: value for frame, value in displayed.items() if value is not None}
        higher = {frame: value for frame, value in displayed.items() if frame != 'M1'}
        biases = {'BUY' if value in {'BULLISH', 'UP'} else 'SELL' if value in {'BEARISH', 'DOWN'} else None for value in higher.values()}
        biases.discard(None)
        bias = next(iter(biases)) if len(biases) == 1 else None
        return result(bool(higher), bias is not None, bias,
                      ['CONFLICTING_VISIBLE_TIMEFRAMES'] if len(biases) > 1 else [] if bias else ['HIGHER_TIMEFRAME_UNOBSERVED'],
                      {'type': 'AI_INTERPRETATION', 'available_timeframes': displayed,
                       'missing_timeframes': [frame for frame in TIMEFRAMES if frame not in displayed]},
                      keys(row, *['trend_' + frame for frame in higher]))


class RiskAgent(VisualAgent):
    key, label = 'visual_risk', 'Risk Management'

    def evaluate(self, ctx, **kwargs):
        structure = kwargs.get('structure', {})
        row = primary(ctx)
        bias = structure.get('bias')
        price = field(row, 'ask') if bias == 'BUY' else field(row, 'bid') if bias == 'SELL' else None
        if price is None and row:
            price = row['observed_price']
        anchor = structure.get('details', {}).get('structural_invalidation')
        if not bias or price is None or anchor is None:
            return result(reasons=['ENTRY_OR_STRUCTURAL_INVALIDATION_UNAVAILABLE'],
                          details={'position_size': None, 'account_balance_verified': False,
                                   'contract_specification_verified': False})
        stop = anchor - ctx['config'].stop_buffer if bias == 'BUY' else anchor + ctx['config'].stop_buffer
        risk = price - stop if bias == 'BUY' else stop - price
        bid, ask = field(row, 'bid'), field(row, 'ask')
        spread = ask - bid if ask is not None and bid is not None else None
        valid = risk > 0 and (spread is None or 0 <= spread <= ctx['config'].max_spread)
        sign = 1 if bias == 'BUY' else -1
        return result(True, valid, bias, [] if valid else ['INVALID_RISK_OR_DISPLAYED_SPREAD'],
                      {'type': 'SUGGESTED_TRADE_LEVELS', 'entry': price, 'stop': stop,
                       'tp1': price + sign * risk, 'tp2': price + sign * risk * 2,
                       'risk_reward': 2., 'risk_reward_by_target': [1., 2.],
                       'target_basis': ['CALCULATED_1R', 'CALCULATED_2R'],
                       'stop_basis': 'OBSERVED_STRUCTURE_PLUS_CONFIGURED_BUFFER',
                       'risk_price_units': risk, 'displayed_spread': spread,
                       'execution_suitability': 'DISPLAYED_SPREAD_ONLY' if spread is not None else 'UNAVAILABLE',
                       'position_size': None, 'position_risk_money': None,
                       'account_balance_verified': False, 'contract_specification_verified': False},
                      keys(row, 'bid', 'ask'))


class ConsensusAgent(VisualAgent):
    key, label = 'visual_consensus', 'Institutional Consensus'

    def evaluate(self, ctx, **kwargs):
        agents = kwargs['agents']
        reasons, conflicts = [], []
        required_sources = ctx.get('required_sources', ('heatcharting', 'tradfye'))
        instrument = ctx.get('instrument', 'XAUUSD')
        if ctx.get('broker_validation', {}).get('status') == 'DEVIATION':
            reasons.append('BROKER_PRICE_DEVIATION')
        for source in required_sources:
            row = ctx['observations'].get(source)
            if row and ('VENDOR_FEED_PAUSED_OR_RESYNCING' in row.get('quality_flags', [])
                        or 'VENDOR_DECISION_UNCONFIRMED' in row.get('quality_flags', [])
                        or field(row, 'vendor_signal') == 'WAIT'):
                reasons.append('VENDOR_SIGNAL_ELIGIBILITY_BLOCKED_' + source.upper())
            if not row or not ctx['fresh'].get(source):
                reasons.append('MISSING_OR_STALE_' + source.upper())
            elif row['instrument'] != instrument or row['timeframe'] != 'M1':
                reasons.append('UNVERIFIED_INSTRUMENT_OR_M1_' + source.upper())
            elif row['observed_price'] is None or any(flag.startswith(('AMBIGUOUS_', 'INVALID_', 'CROSSED_')) for flag in row['quality_flags']):
                reasons.append('INVALID_VISIBLE_PRICE_CONTEXT_' + source.upper())
        structure, risk = agents.get('visual_structure', {}), agents.get('visual_risk', {})
        bias = structure.get('bias')
        if not structure.get('approved') or not bias:
            reasons.append('PRICE_STRUCTURE_CONFIRMATION_REQUIRED')
        if not risk.get('approved'):
            reasons.append('VALID_ENTRY_AND_STRUCTURAL_STOP_REQUIRED')
        for required in tuple(source + '_visual' for source in required_sources) + ('visual_structure', 'visual_risk'):
            if agents.get(required, {}).get('status') == 'ERROR':
                reasons.append('MANDATORY_AGENT_ERROR_' + required.upper())
        first, second = ctx['observations'].get('heatcharting'), ctx['observations'].get('tradfye')
        agreement = False
        comparable = len(required_sources) == 2 and all(row and row.get('instrument') == instrument and row.get('timeframe') == 'M1' and
                         ctx['fresh'].get(source) and isinstance(row.get('observed_price'), (float, int)) and
                         math.isfinite(row['observed_price']) and row['observed_price'] > 0 and
                         not any(flag.startswith(('AMBIGUOUS_', 'INVALID_', 'CROSSED_', 'BROWSER_')) for flag in row.get('quality_flags', []))
                         for source, row in (('heatcharting', first), ('tradfye', second)))
        if comparable:
            agreement = abs(first['observed_price'] - second['observed_price']) <= ctx['config'].max_source_deviation
            if not agreement:
                reasons.append('SOURCE_PRICE_CONFLICT')
        groups = {}
        mapping = {'structure': 'visual_structure', 'liquidity': 'visual_liquidity',
                   'orderflow': 'visual_orderflow', 'momentum': 'visual_momentum',
                   'multitimeframe': 'visual_multitimeframe', 'risk': 'visual_risk'}
        for group, key in mapping.items():
            row = agents.get(key, {})
            if any(reason.startswith('CONFLICTING_') for reason in row.get('reasons', [])):
                conflicts.append(key)
            if row.get('bias') and bias and row['bias'] != bias:
                conflicts.append(key)
            if row.get('available') and row.get('approved') and (row.get('bias') in (None, bias)):
                groups[group] = set(row.get('evidence_keys', []))
        # Source agreement contributes only the second source's independent fact.
        if comparable and agreement and second:
            groups['source_agreement'] = set(keys(second, 'price', 'ask', 'bid'))
        trap = agents.get('visual_trap', {})
        if trap.get('bias') and bias and trap['bias'] != bias:
            conflicts.append('visual_trap')
        if conflicts:
            reasons.append('CONFLICTING_DIRECTIONAL_EVIDENCE')
        used: set[str] = set()
        scored: dict[str, float] = {}
        for group in sorted(groups, key=lambda key: -ctx['config'].weights[key]):
            lineage = groups[group]
            novel = lineage - used
            # Do not credit a second agent for the same underlying displayed facts.
            if novel and not (lineage & used):
                scored[group] = ctx['config'].weights[group]
                used.update(lineage)
        confidence = sum(scored.values()) / sum(ctx['config'].weights.values()) * 100
        if len(scored) < ctx['config'].minimum_evidence_groups:
            reasons.append('INSUFFICIENT_INDEPENDENT_EVIDENCE_GROUPS')
        if confidence < ctx['config'].min_confidence:
            reasons.append('EVIDENCE_SCORE_BELOW_THRESHOLD')
        if not ctx['config'].enabled:
            reasons.append('VISUAL_ANALYSIS_DISABLED')
        event = structure.get('details', {}).get('event', '')
        liquidity = agents.get('visual_liquidity', {})
        category = 'MOMENTUM'
        if event in {'BREAKOUT', 'BREAKDOWN'}:
            category = 'BREAKOUT'
        elif 'SWEEP' in event and liquidity.get('approved'):
            category = 'LIQUIDITY SWEEP'
        elif trap.get('bias') == bias and trap.get('details', {}).get('event'):
            category = 'REVERSAL'
        elif all(agents.get(key, {}).get('approved') and agents[key].get('bias') == bias for key in ('visual_liquidity', 'visual_orderflow', 'visual_multitimeframe')) and confidence >= 75:
            category = 'HIGH-CONVICTION'
        elif not agents.get('visual_momentum', {}).get('approved'):
            category = 'OPPORTUNISTIC'
        return result(True, not reasons, bias if not reasons else None, list(dict.fromkeys(reasons)),
                      {'direction': bias if not reasons else 'WAIT', 'candidate_direction': bias,
                       'category': category + ' ' + bias if bias else 'WAIT / NO TRADE',
                       'confidence': confidence, 'score_is_probability': False,
                       'available_evidence': sorted(scored),
                       'missing_evidence': sorted(set(ctx['config'].weights) - set(groups)),
                       'correlated_evidence_not_counted': sorted(set(groups) - set(scored)),
                       'conflicting_evidence': conflicts, 'group_scores': scored,
                       'source_agreement': agreement,
                       'required_sources': list(required_sources),
                       'cross_instrument_comparison': 'UNAVAILABLE_DIFFERENT_MARKETS' if len(required_sources) == 1 else 'SAME_INSTRUMENT_ONLY',
                       'source_comparison_status': 'MATCH' if comparable and agreement else 'DEVIATION' if comparable else 'UNAVAILABLE_INCOMPATIBLE_OR_STALE_CONTEXT',
                       'data_quality': 'VISUAL_OBSERVATION'}, list(used))


def create_agents(sources=('heatcharting', 'tradfye')):
    return [*(ObservationAgent(source) for source in sources), StructureAgent(),
            LiquidityAgent(), OrderFlowAgent(), MomentumAgent(), VolatilityAgent(), TrapAgent(),
            MultiTimeframeAgent(), RiskAgent(), ConsensusAgent()]
