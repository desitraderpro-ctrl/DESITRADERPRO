"""Durable execution contracts. Transport delivery never implies a broker fill."""

import hashlib
import hmac
import json
import sqlite3
import time
from decimal import Decimal
from typing import Literal

from pydantic import Field

from .db import utc_now
from .models import StrictModel


class Intent(StrictModel):
    intent_id: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    idempotency_key: str = Field(min_length=1, max_length=256)
    account_id: str
    expected_login: int = Field(gt=0)
    expected_server: str = Field(min_length=1, pattern=r"^[^|\r\n]+$")
    symbol: str = Field(min_length=1, max_length=40, pattern=r"^[^|\r\n]+$")
    side: Literal["BUY", "SELL"]
    volume: Decimal = Field(gt=0)
    stop_loss: Decimal = Field(gt=0)
    take_profit: Decimal = Field(gt=0)
    expires_ms: int = Field(gt=0)
    max_spread_points: int = Field(ge=1)
    max_quote_age_ms: int = Field(ge=50, le=5000)
    magic: int = Field(ge=1)


ALLOWED = {
    "QUEUED": {"SUBMITTED", "EXPIRED", "REJECTED"},
    "SUBMITTED": {"BROKER_ACKNOWLEDGED", "PARTIALLY_FILLED", "FILLED", "REJECTED", "UNKNOWN"},
    "BROKER_ACKNOWLEDGED": {"PARTIALLY_FILLED", "FILLED", "REJECTED", "UNKNOWN"},
    "PARTIALLY_FILLED": {"FILLED", "CLOSE_REQUESTED", "RECONCILED", "UNKNOWN"},
    "FILLED": {"CLOSE_REQUESTED", "RECONCILED", "UNKNOWN"},
    "CLOSE_REQUESTED": {"RECONCILED", "UNKNOWN"},
    "UNKNOWN": {"RECONCILED"},
}


class ExecutionLedger:
    def __init__(self, db):
        self.db = db

    def queue(self, intent: Intent, approved: bool, now_ms=None):
        now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        if not approved:
            raise ValueError("RISK_APPROVAL_REQUIRED")
        if intent.expires_ms <= now_ms or intent.expires_ms - now_ms > 5000:
            raise ValueError("INVALID_INTENT_EXPIRY")
        try:
            return self.db.add(
                "orders",
                intent.model_dump(mode="json"),
                account_id=intent.account_id,
                symbol=intent.symbol,
                state="QUEUED",
                key=intent.idempotency_key,
                record_id=intent.intent_id,
            )
        except sqlite3.IntegrityError:
            with self.db.connection() as c:
                old = c.execute(
                    "SELECT id,payload FROM orders WHERE idempotency_key=?",
                    (intent.idempotency_key,),
                ).fetchone()
            if old and json.loads(old["payload"]) == intent.model_dump(mode="json"):
                return old["id"]
            raise ValueError("IDEMPOTENCY_CONFLICT") from None

    def transition(self, intent_id, new_state, broker_evidence=None):
        with self.db.connection() as c:
            row = c.execute("SELECT * FROM orders WHERE id=?", (intent_id,)).fetchone()
            if not row or new_state not in ALLOWED.get(row["state"], set()):
                raise ValueError("INVALID_ORDER_TRANSITION")
            if new_state in ("FILLED", "PARTIALLY_FILLED", "RECONCILED"):
                if (
                    not broker_evidence
                    or broker_evidence.get("source") != "MT5_BROKER"
                    or not broker_evidence.get("deal_id")
                ):
                    raise ValueError("BROKER_CONFIRMATION_REQUIRED")
                if broker_evidence.get("account_id") != row["account_id"]:
                    raise ValueError("WRONG_ACCOUNT_EVIDENCE")
            c.execute("UPDATE orders SET state=? WHERE id=?", (new_state, intent_id))
        self.db.audit(
            "execution", "ORDER_STATE", intent_id, {"state": new_state, "time": utc_now()}
        )

    def recover_uncertain(self):
        with self.db.connection() as c:
            c.execute(
                "UPDATE orders SET state='UNKNOWN' WHERE state IN ('SUBMITTED','BROKER_ACKNOWLEDGED','CLOSE_REQUESTED')"
            )
            c.execute("UPDATE orders SET state='EXPIRED' WHERE state='QUEUED'")


def sign_message(payload: bytes, key: bytes):
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def verify_message(payload: bytes, signature: str, key: bytes):
    return hmac.compare_digest(sign_message(payload, key), signature)


def estimate_net_profit(floating_profit, swap, exit_commission, slippage_buffer):
    values = (floating_profit, swap, exit_commission, slippage_buffer)
    if any(v is None for v in values):
        raise ValueError("EXIT_COSTS_UNAVAILABLE")
    p, s, c, b = (Decimal(str(v)) for v in values)
    if not all(v.is_finite() for v in (p, s, c, b)) or c < 0 or b < 0:
        raise ValueError("INVALID_EXIT_COSTS")
    return p + s - c - b
