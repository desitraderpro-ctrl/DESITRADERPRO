"""Independent upstream signals mapped to actual broker quotes; no consensus."""
import copy
import hashlib
import math
import time

from .adapters import number
from .scalp_plans import project_risk_levels


class IndependentSignalStreams:
    def __init__(self):
        self.rows = {}
        self.previous_validations = []
        self.identity = None
        self.revision = 0

    def reset(self):
        retired = [{**row, 'status':'INVALID', 'reasons':['MT5_SOURCE_CHANGED']}
                   for row in self.rows.values() if row.get('validated_at_ms')]
        self.previous_validations = sorted(
            retired + self.previous_validations, key=lambda row:row['validated_at_ms'], reverse=True
        )[:20]
        self.rows.clear()
        self.identity = None
        self.revision += 1

    def update(self, sources, quote, settings, specification=None, now_ms=None):
        now = int(time.time()*1000) if now_ms is None else now_ms
        identity = (quote.get('account_id'), quote.get('session_id'))
        if identity != self.identity:
            self.reset()
            self.identity = identity
        spec = specification or {}
        bid, ask = number(quote.get('bid')), number(quote.get('ask'))
        stamp = quote.get('timestamp_ms')
        fresh = bool(bid and ask and 0 < bid <= ask and quote.get('quote_valid') and isinstance(stamp, int) and
                     -settings.max_clock_lead_ms <= now-stamp <= settings.max_feed_age_ms)
        present = set()
        for source in sources:
            department, original_id = source['department'], source.get('source_id')
            if not original_id:
                continue
            key = hashlib.sha256(f'{department}:{original_id}:{identity}'.encode()).hexdigest()
            present.add(key)
            previous = self.rows.get(key)
            # Adapter copies are immutable versions; only the mapped row changes.
            row = {**source, 'id':key, 'account_id':identity[0], 'session_id':identity[1],
                   'symbol':'XAUUSD', 'broker_symbol':quote.get('broker_symbol'),
                   'score_gate_used':False, 'consensus_required':False,
                   'external_quote_required':False, 'quote_timestamp_ms':quote.get('timestamp_ms'),
                   'quote_arrival_monotonic_ns':quote.get('arrival_monotonic_ns'),
                   'execution_status':previous.get('execution_status','EXECUTION_BLOCKED') if previous else 'EXECUTION_BLOCKED',
                   'execution_command_id':previous.get('execution_command_id') if previous else None}
            reasons = []
            if not settings.enabled:
                reasons.append('DEPARTMENT_C_DISABLED')
            if quote.get('unexpected_jump'):
                reasons.append('ABNORMAL_MT5_PRICE_JUMP')
            action, issued, expires = source.get('action'), source.get('issued_at_ms'), source.get('expires_at_ms')
            if action not in ('BUY','SELL') or not source.get('valid'):
                reasons.append('UPSTREAM_SIGNAL_INVALID')
            if source.get('timeframe') != 'M1':
                reasons.append('UPSTREAM_TIMEFRAME_NOT_M1')
            if not isinstance(issued,int) or issued > now+settings.max_clock_lead_ms:
                reasons.append('UPSTREAM_TIMESTAMP_INVALID')
            if not isinstance(expires,int) or expires <= now or (isinstance(issued,int) and expires <= issued):
                reasons.append('SIGNAL_EXPIRED')
            if not fresh:
                reasons.append('FEED_STALE')
            entry = ask if action == 'BUY' else bid if action == 'SELL' else None
            old_entry, old_stop = number(source.get('original_entry')), number(source.get('original_stop'))
            supplied_targets = source.get('original_targets')
            targets = [number(v) for v in supplied_targets] if isinstance(supplied_targets, (list, tuple)) else []
            targets = [v for v in targets if v is not None]
            side = 1 if action == 'BUY' else -1
            geometry = bool(old_entry and old_entry>0 and old_stop and old_stop>0 and targets and all(v and v>0 and side*(v-old_entry)>0 for v in targets)
                            and side*(old_entry-old_stop)>0)
            if not geometry:
                reasons.append('UPSTREAM_PROTECTIVE_REFERENCES_INVALID')
            refs = copy.deepcopy(previous.get('references')) if previous else None
            signature = (old_entry,old_stop,tuple(targets))
            if fresh and geometry and (not refs or refs.get('upstream_geometry')!=signature):
                # Preserve relative risk geometry, never copy external price levels.
                # The current broker quote is the sole anchor. This projection is
                # labelled as a reference, not a learned conversion probability.
                anchor = refs['anchor'] if refs else entry
                mapped = project_risk_levels(anchor, old_entry, old_stop, targets)
                if mapped is None:
                    reasons.append('UPSTREAM_PROTECTIVE_REFERENCES_INVALID')
                    refs = None
                else:
                    step = number(spec.get('trade_tick_size')) or number(spec.get('point'))
                    def normalize(value):
                        if step and step > 0:
                            ticks = value/step
                            value = round(ticks)*step if math.isfinite(ticks) else value
                        digits = spec.get('digits')
                        return round(value,digits) if isinstance(digits,int) else value
                    refs = {'anchor':anchor,'entry':entry,'stop':normalize(mapped['stop']),
                            'targets':[normalize(v) for v in mapped['targets']],
                            'upstream_geometry':signature,
                            'source':'ACTUAL_MT5_QUOTE_WITH_UPSTREAM_RELATIVE_RISK_GEOMETRY',
                            'mapping_method':'RELATIVE_DISTANCE_PROJECTION', 'broker_rules_verified':False,
                            'created_at_ms':now}
            if refs:
                refs['entry'] = entry
                if entry and abs(entry-refs['anchor']) > settings.max_entry_deviation_price:
                    reasons.append('ENTRY_PRICE_DEVIATION')
                if entry and (not math.isfinite(refs['stop']) or side*(entry-refs['stop'])<=0 or
                              any(side*(v-entry)<=0 for v in refs['targets'])):
                    reasons.append('PROTECTIVE_REFERENCES_CROSSED')
            row.update(references=refs, status='SIGNAL_EXPIRED' if 'SIGNAL_EXPIRED' in reasons else
                       'FEED_STALE' if 'FEED_STALE' in reasons else 'INVALID' if reasons else 'LIVE_SIGNALS_AVAILABLE',
                       reasons=reasons, received_at_ms=previous.get('received_at_ms',now) if previous else now,
                       mapped_at_ms=now, quote_age_ms=now-stamp if isinstance(stamp,int) else None,
                       mapping_latency_ms=0.)
            validated_at = previous.get('validated_at_ms') if previous else None
            if validated_at is not None or not reasons:
                row['validated_at_ms'] = now if validated_at is None else validated_at
            self.rows[key] = row
        for key, row in self.rows.items():
            if key not in present:
                row.update(status='INVALID',reasons=['UPSTREAM_SIGNAL_NO_LONGER_VALID'])
        if len(self.rows)>500:
            keep = sorted(self.rows,key=lambda k:self.rows[k].get('received_at_ms',0),reverse=True)[:500]
            self.rows = {key:self.rows[key] for key in keep}
        self.revision += 1

    def snapshot(self):
        rows = sorted(self.rows.values(),key=lambda r:r.get('received_at_ms',0),reverse=True)
        def public(row):
            return copy.deepcopy({key:value for key,value in row.items() if key!='original'})
        def department_rows(department):
            active = [public(r) for r in rows if r['department']==department and r['status']=='LIVE_SIGNALS_AVAILABLE']
            inactive_rows = [r for r in rows if r['department']==department and r['status']!='LIVE_SIGNALS_AVAILABLE'][:30]
            inactive = [public(r) for r in inactive_rows]
            return active+inactive
        current_ids = {row['id'] for row in rows}
        previous = [row for row in self.previous_validations if row['id'] not in current_ids]
        recent = sorted((row for row in rows+previous if row.get('validated_at_ms')),
                        key=lambda row:row['validated_at_ms'], reverse=True)[:20]
        return {'department_a':department_rows('A'),
                'department_b':department_rows('B'),
                'signals':[public(r) for r in rows if r['status']=='LIVE_SIGNALS_AVAILABLE'],
                'recent_validated':[public(r) for r in recent],
                'history':[public(r) for r in rows[:100]], 'revision':self.revision}
