"""Bounded observation fingerprints; MT5 does not supply global trade IDs."""

import hashlib
import json
from collections import OrderedDict


class ObservationIdentities:
    def __init__(self, capacity=20000):
        self.capacity = capacity
        self.rows: OrderedDict[tuple, dict[int | None, str]] = OrderedDict()
        self.size = 0

    def observe(self, fields, ordinal):
        """Return the retained identity and whether it was already observed.

        An unclassified callback can match multiple identical CopyTicks rows.
        Count it once, promote it to the first canonical ordinal without adding
        volume, then retain subsequent distinct canonical ordinals. This is a
        conservative receipt fingerprint, never a fabricated exchange trade ID.
        """
        fields = tuple(fields)
        group = self.rows.get(fields)
        if group:
            if ordinal in group:
                return group[ordinal], True
            if ordinal is None:
                return next(iter(group.values())), True
            if None in group:
                key = group.pop(None)
                group[ordinal] = key
                return key, True
        key = hashlib.sha256(json.dumps([*fields, ordinal], separators=(',', ':')).encode()).hexdigest()
        self.rows.setdefault(fields, {})[ordinal] = key
        self.size += 1
        while self.size > self.capacity:
            _, evicted = self.rows.popitem(last=False)
            self.size -= len(evicted)
        return key, False
