"""Permission-gated normalized producers, separate from vendor browser sessions.

These adapters do not discover private endpoints or extract browser data. An
approved producer must supply documented numerical events through the local API.
"""
import json
from pathlib import Path
from urllib.parse import urlparse

from pydantic import ValidationError

from .models import MarketEvent, SourceApproval

SOURCES = {'heatcharting': 'HeatCharting', 'tradfye': 'Tradfye'}
APPROVAL_FILENAME = 'institutional-source-approvals.json'


def load_approvals(path: Path) -> tuple[list[SourceApproval], str | None]:
    """Load operator-recorded permissions; malformed files fail closed as a unit.

    Approval records contain public documentation and instrument metadata only.
    Passwords, access codes, API keys, cookies and endpoint tokens have no schema
    field and must stay with the authorized producer's credential store.
    """
    if not path.exists():
        return [], 'NO_APPROVED_INTERFACE_CONFIGURED'
    try:
        if path.stat().st_size > 65536:
            return [], 'APPROVAL_FILE_TOO_LARGE'
        with path.open(encoding='utf-8') as handle:
            records = json.load(handle)
        if not isinstance(records, list) or not 1 <= len(records) <= 2:
            return [], 'INVALID_APPROVAL_CONFIGURATION'
        approvals = [SourceApproval.model_validate(record) for record in records]
        if len({row.source for row in approvals}) != len(approvals):
            return [], 'DUPLICATE_SOURCE_APPROVAL'
        for row in approvals:
            url = urlparse(row.documentation_url)
            if (url.username or url.password or url.query or url.fragment
                    or not url.hostname or url.scheme != 'https'):
                return [], 'DOCUMENTATION_MUST_BE_PUBLIC_CREDENTIAL_FREE_HTTPS'
            if len(set(row.fields)) != len(row.fields):
                return [], 'DUPLICATE_DECLARED_FIELD'
        return approvals, None
    except (OSError, UnicodeError, ValueError, TypeError, ValidationError):
        # Never include validation input, raw file contents or exception text.
        return [], 'INVALID_APPROVAL_CONFIGURATION'


class WebsiteDataAdapter:
    source: str

    def __init__(self, approval: SourceApproval | None):
        if approval is not None and approval.source != self.source:
            raise ValueError('Approval source does not match adapter')
        self.approval = approval

    def validate(self, event: MarketEvent) -> None:
        approval = self.approval
        if approval is None:
            raise ValueError('No documented authorized numerical interface is configured')
        if event.source != self.source:
            raise ValueError('Event source does not match adapter')
        if event.instrument != approval.instrument:
            raise ValueError('Instrument identity does not match the approved source mapping')
        if event.kind not in approval.fields:
            raise ValueError('The approved interface does not declare this data field')


class HeatChartingDataAdapter(WebsiteDataAdapter):
    source = 'heatcharting'


class TradfyeDataAdapter(WebsiteDataAdapter):
    source = 'tradfye'


class AdapterRegistry:
    def __init__(self, approvals: list[SourceApproval], error: str | None = None):
        lookup = {row.source: row for row in approvals}
        self.adapters = {'heatcharting': HeatChartingDataAdapter(lookup.get('heatcharting')),
                         'tradfye': TradfyeDataAdapter(lookup.get('tradfye'))}
        self.error = error

    def validate(self, event: MarketEvent) -> None:
        self.adapters[event.source].validate(event)

    def annotate(self, snapshot: dict) -> dict:
        """Preserve the engine's live health for approved sources."""
        rows = {row['source']: row for row in snapshot.get('sources', [])}
        for source, adapter in self.adapters.items():
            row = rows.setdefault(source, {'source': source, 'label': SOURCES[source]})
            if adapter.approval is None:
                row.update(status='UNAVAILABLE_APPROVED_INTERFACE', instrument=None,
                           fields={kind: False for kind in ('quote', 'trade', 'book', 'reference')},
                           reason=self.error or 'NO_APPROVED_INTERFACE_CONFIGURED',
                           last_event_ms=None,
                           clock_note='No numerical source clock has been verified')
                row['visible_workspace_note'] = (
                    'The embedded website retains its own live browser session. '
                    'No approved numerical feed is connected to this signal engine.')
        snapshot['sources'] = list(rows.values())
        snapshot['analysis_only'] = True
        snapshot['browser_data_extraction'] = False
        return snapshot
