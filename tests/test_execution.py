import secrets
from decimal import Decimal
from uuid import uuid4

import pytest

from desitraderpro.db import Database, utc_now
from desitraderpro.execution import (
    ExecutionLedger,
    Intent,
    estimate_net_profit,
    sign_message,
    verify_message,
)


def ledger(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    with db.connection() as c:
        c.execute("INSERT INTO brokers VALUES('b','Fixture')")
        c.execute("INSERT INTO credential_refs VALUES('fixture-ref','TEST_ONLY',?)", (utc_now(),))
        c.execute(
            "INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) VALUES('a','b','Fixture',1,'Fixture','DEMO','DISCONNECTED','fixture-ref','fixture','[]','{}',?)",
            (utc_now(),),
        )
    return ExecutionLedger(db)


def intent():
    return Intent(
        intent_id=str(uuid4()),
        idempotency_key="a|strategy|signal|buy",
        account_id="a",
        expected_login=1,
        expected_server="Fixture",
        symbol="GOLD.a",
        side="BUY",
        volume="0.01",
        stop_loss="99",
        take_profit="103",
        expires_ms=1004000,
        max_spread_points=30,
        max_quote_age_ms=500,
        magic=410001,
    )


def test_duplicate_does_not_create_second_order(tmp_path):
    book = ledger(tmp_path)
    i = intent()
    assert book.queue(i, True, 1000000) == book.queue(i, True, 1000000)
    assert len(book.db.records("orders")) == 1
    with pytest.raises(ValueError, match="IDEMPOTENCY_CONFLICT"):
        book.queue(i.model_copy(update={"volume": Decimal("0.02")}), True, 1000000)


def test_expiry_and_risk_approval(tmp_path):
    book = ledger(tmp_path)
    with pytest.raises(ValueError, match="RISK_APPROVAL_REQUIRED"):
        book.queue(intent(), False, 1000000)
    with pytest.raises(ValueError, match="INVALID_INTENT_EXPIRY"):
        book.queue(intent(), True, 1005000)


def test_fill_requires_broker_evidence_and_restart_blocks_retry(tmp_path):
    book = ledger(tmp_path)
    i = intent()
    book.queue(i, True, 1000000)
    book.transition(i.intent_id, "SUBMITTED")
    with pytest.raises(ValueError, match="BROKER_CONFIRMATION_REQUIRED"):
        book.transition(i.intent_id, "FILLED")
    book.recover_uncertain()
    assert book.db.records("orders")[0]["state"] == "UNKNOWN"
    with pytest.raises(ValueError, match="INVALID_ORDER_TRANSITION"):
        book.transition(i.intent_id, "SUBMITTED")
    book.transition(
        i.intent_id,
        "RECONCILED",
        {"source": "MT5_BROKER", "deal_id": "test-deal", "account_id": "a"},
    )


def test_partial_fill_and_wrong_account_evidence(tmp_path):
    book = ledger(tmp_path)
    i = intent()
    book.queue(i, True, 1000000)
    book.transition(i.intent_id, "SUBMITTED")
    with pytest.raises(ValueError, match="WRONG_ACCOUNT_EVIDENCE"):
        book.transition(
            i.intent_id,
            "PARTIALLY_FILLED",
            {"source": "MT5_BROKER", "deal_id": "test-deal", "account_id": "other"},
        )
    book.transition(
        i.intent_id,
        "PARTIALLY_FILLED",
        {"source": "MT5_BROKER", "deal_id": "test-deal", "account_id": "a"},
    )
    book.transition(i.intent_id, "CLOSE_REQUESTED")
    assert book.db.records("orders")[0]["state"] == "CLOSE_REQUESTED"


def test_message_integrity_and_costs():
    key = secrets.token_bytes(32)
    data = b"fixture-intent"
    signature = sign_message(data, key)
    assert verify_message(data, signature, key)
    assert not verify_message(b"tampered", signature, key)
    assert estimate_net_profit("5", "-1", "2", "1") == 1
    with pytest.raises(ValueError, match="EXIT_COSTS_UNAVAILABLE"):
        estimate_net_profit("5", "0", None, "1")
