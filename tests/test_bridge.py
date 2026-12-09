"""Native transport regressions use synthetic identities and no broker orders."""
import secrets
import socket
import time
from pathlib import Path

import pytest

from desitraderpro.bridge import LoopbackBridge, NativeProtocol, provision_native_agent


def protocol(capacity=256):
    token = secrets.token_hex(32)
    return NativeProtocol("a", "s", 123, "Fixture", token, ["GOLD.a"], capacity), token


def register(p, token):
    event = p.receive(f"HELLO|{token}|a|s|123|Fixture".encode())
    assert event["kind"] == "registered"
    assert p.events.get_nowait() == event


def test_auth_handshake_identity_and_redacted_events():
    p, token = protocol()
    with pytest.raises(ValueError, match="AUTHENTICATION_FAILED"):
        p.receive(b"HELLO|wrong|a|s|123|Fixture")
    with pytest.raises(ValueError, match="TERMINAL_IDENTITY_MISMATCH"):
        p.receive(f"HELLO|{token}|a|s|999|Fixture".encode())
    register(p, token)
    now = int(time.time() * 1000)
    event = p.receive(f"TICK|{token}|a|s|GOLD.a|1|{now}|100|101|0|0".encode())
    assert event["payload"]["source"] == "MT5_MQL5_ON_TICK"
    assert event["payload"]["volume_real"] is None
    assert token not in str(event)
    assert p.receive(f"TICK|{token}|a|s|GOLD.a|1|{now}|100|101|0|0".encode()) is None


def test_backpressure_is_explicit():
    p, token = protocol(1)
    register(p, token)
    p.receive(f"HEARTBEAT|{token}|a|s|0|0".encode())
    with pytest.raises(ValueError, match="BRIDGE_BACKPRESSURE"):
        p.receive(f"HEARTBEAT|{token}|a|s|0|0".encode())
    assert p.overflowed
    p.disconnected()
    assert p.health()["status"] == "NOT_CONNECTED"
    assert p.health()["overflowed"]


def test_actual_loopback_socket_fragmented_packet_and_disconnect():
    p, token = protocol()
    bridge = LoopbackBridge(p)
    bridge.start()
    try:
        with socket.create_connection(("127.0.0.1", bridge.port)) as client:
            wire = f"HELLO|{token}|a|s|123|Fixture\nHEARTBEAT|{token}|a|s|2|0\n".encode()
            client.sendall(wire[:15])
            client.sendall(wire[15:])
            assert p.events.get(timeout=3)["kind"] == "registered"
            event = p.events.get(timeout=3)
            assert event["kind"] == "heartbeat"
            assert event["account_id"] == "a"
            assert bridge.health()["status"] == "CONNECTED"
            subscription = client.recv(4096).decode()
            assert subscription.endswith("|GOLD.a\n")
        event = p.events.get(timeout=3)
        assert event["kind"] == "disconnected"
        assert not p.authenticated
    finally:
        bridge.close()
    assert not bridge.thread.is_alive()


@pytest.mark.parametrize("number", ["NaN", "sNaN", "Infinity", "-Infinity", "not-a-number"])
@pytest.mark.parametrize("field", range(7, 11))
def test_invalid_decimal_is_a_validation_error(number, field):
    p, token = protocol()
    register(p, token)
    fields = ["TICK", token, "a", "s", "GOLD.a", "1", str(int(time.time()*1000)),
              "100", "101", "0", "0"]
    fields[field] = number
    with pytest.raises(ValueError, match="INVALID_NUMBER"):
        p.receive("|".join(fields).encode())


def test_non_ascii_authentication_token_does_not_kill_listener():
    p, token = protocol()
    bridge = LoopbackBridge(p)
    bridge.start()
    try:
        with socket.create_connection(("127.0.0.1", bridge.port)) as client:
            client.sendall("HELLO|synthetic-\u20ac|a|s|123|Fixture\n".encode())
            client.settimeout(3)
            assert client.recv(1) == b""
        assert bridge.thread.is_alive()
        with socket.create_connection(("127.0.0.1", bridge.port)) as client:
            client.sendall(f"HELLO|{token}|a|s|123|Fixture\n".encode())
            assert p.events.get(timeout=3)["kind"] == "registered"
    finally:
        bridge.close()


def test_malformed_decimal_connection_can_be_followed_by_new_client():
    p, token = protocol()
    bridge = LoopbackBridge(p)
    bridge.start()
    try:
        with socket.create_connection(("127.0.0.1", bridge.port)) as client:
            wire = f"HELLO|{token}|a|s|123|Fixture\nTICK|{token}|a|s|GOLD.a|1|1|NaN|101|0|0\n"
            client.sendall(wire.encode())
            assert p.events.get(timeout=3)["kind"] == "registered"
            error = p.events.get(timeout=3)
            assert error["kind"] == "disconnected"
            assert error["payload"]["reason"] == "INVALID_NUMBER"
        assert bridge.thread.is_alive()
        with socket.create_connection(("127.0.0.1", bridge.port)) as client:
            client.sendall(f"HELLO|{token}|a|s|123|Fixture\n".encode())
            assert p.events.get(timeout=3)["kind"] == "registered"
    finally:
        bridge.close()


@pytest.mark.parametrize("wire", ["HEARTBEAT|0", "HEARTBEAT|-1|0", "RESULT|id",
                                    "TRANSACTION|1|2|3|4|5"])
def test_control_event_schema_validation(wire):
    p, token = protocol()
    register(p, token)
    kind, fields = wire.split("|", 1)
    with pytest.raises(ValueError):
        p.receive(f"{kind}|{token}|a|s|{fields}".encode())


def test_heartbeat_freshness_and_session_restart(monkeypatch):
    p, token = protocol()
    clock = [100.0]
    monkeypatch.setattr("desitraderpro.bridge.time.monotonic", lambda: clock[0])
    register(p, token)
    assert p.health()["status"] == "STALE"
    p.receive(f"HEARTBEAT|{token}|a|s|1|2".encode())
    assert p.health()["status"] == "CONNECTED"
    assert p.health()["dropped"] == 2
    clock[0] += 6
    assert p.health()["status"] == "STALE"
    now = int(time.time()*1000)
    p.receive(f"TICK|{token}|a|s|GOLD.a|99|{now}|100|101|0|0".encode())
    p.disconnected()
    assert not p.authenticated
    p.receive(f"HELLO|{token}|a|s|123|Fixture".encode())
    assert p.receive(f"TICK|{token}|a|s|GOLD.a|1|{now}|100|101|0|0".encode())


@pytest.mark.parametrize(("kind", "source"), [("QUOTE", "MT5_MQL5_TIMER"),
                                                ("COPYTICK", "MT5_MQL5_COPY_TICKS")])
def test_native_data_provenance(kind, source):
    p, token = protocol()
    register(p, token)
    now = int(time.time()*1000)
    event = p.receive(f"{kind}|{token}|a|s|GOLD.a|1|{now}|100|101|0|0".encode())
    assert event["payload"]["source"] == source


@pytest.mark.parametrize("offset", [7200, -18000, 20700])
def test_broker_clock_converts_ticks_to_utc_and_preserves_original(offset):
    p, token = protocol()
    register(p, token)
    now = int(time.time()) * 1000
    clock = p.receive(f"CLOCK|{token}|a|s|{now//1000+offset}|{now//1000}".encode(), now)
    assert clock["payload"]["broker_utc_offset_seconds"] == offset
    broker_ms = now + offset * 1000
    tick = p.receive(f"COPYTICK|{token}|a|s|GOLD.a|1|{broker_ms}|100|101|0|0".encode(), now)
    assert tick["payload"]["time_msc"] == now
    assert tick["payload"]["broker_time_msc"] == broker_ms
    assert tick["payload"]["broker_utc_offset_seconds"] == offset
    # Normalization must still reject stale and future quotes.
    assert p.receive(f"COPYTICK|{token}|a|s|GOLD.a|2|{broker_ms-6000}|100|101|0|0".encode(), now) is None
    assert p.receive(f"COPYTICK|{token}|a|s|GOLD.a|3|{broker_ms+2000}|100|101|0|0".encode(), now) is None
    assert p.health()["tick_counters"]["stale"] == 1
    assert p.health()["tick_counters"]["clock_skew"] == 1


def test_broker_clock_requires_fresh_utc_and_resets_on_new_session(monkeypatch):
    p, token = protocol()
    register(p, token)
    now = int(time.time()) * 1000
    with pytest.raises(ValueError, match="CLOCK_NOT_CURRENT"):
        p.receive(f"CLOCK|{token}|a|s|{now//1000+7200}|{now//1000-60}".encode(), now)
    with pytest.raises(ValueError, match="INVALID_BROKER_OFFSET"):
        p.receive(f"CLOCK|{token}|a|s|{now//1000+86400}|{now//1000}".encode(), now)
    p.receive(f"CLOCK|{token}|a|s|{now//1000+7200}|{now//1000}".encode(), now)
    assert p.timestamp_fields(now+7200000)["time_msc"] == now
    monkeypatch.setattr("desitraderpro.bridge.time.monotonic", lambda: p.last_clock+61)
    assert p.timestamp_fields(now+7200000) == {"time_msc": now+7200000}
    p.disconnected()
    p.receive(f"HELLO|{token}|a|s|123|Fixture".encode())
    assert p.broker_utc_offset_seconds is None


def test_subscription_changes_are_data_only_and_accept_multiple_symbols():
    p, token = protocol()
    bridge = LoopbackBridge(p)
    bridge.subscribe(["GOLD.a", "EURUSD"])
    bridge.start()
    try:
        with socket.create_connection(("127.0.0.1", bridge.port)) as client:
            client.sendall(f"HELLO|{token}|a|s|123|Fixture\n".encode())
            client.settimeout(3)
            assert client.recv(4096).decode().endswith("|GOLD.a,EURUSD\n")
            assert p.symbols == {"GOLD.a", "EURUSD"}
            bridge.subscribe(["USDJPY"])
            assert client.recv(4096).decode().endswith("|USDJPY\n")
            assert p.symbols == {"USDJPY"}
            with pytest.raises(ValueError):
                bridge.subscribe(["EURUSD\nORDER"])
            assert p.symbols == {"USDJPY"}
    finally:
        bridge.close()


def test_coalesced_frames_and_oversized_frame():
    p, token = protocol(capacity=512)
    bridge = LoopbackBridge(p)
    bridge.start()
    try:
        with socket.create_connection(("127.0.0.1", bridge.port)) as client:
            wire = f"HELLO|{token}|a|s|123|Fixture\n" + f"HEARTBEAT|{token}|a|s|0|0\n" * 300
            assert len(wire) > 16384
            client.sendall(wire.encode())
            assert p.events.get(timeout=3)["kind"] == "registered"
            for _ in range(300):
                assert p.events.get(timeout=3)["kind"] == "heartbeat"
            client.sendall(b"x" * 16385 + b"\n")
            assert p.events.get(timeout=3)["kind"] == "disconnected"
            assert p.health()["last_error"] == "MESSAGE_TOO_LARGE"
    finally:
        bridge.close()


def test_provisioned_session_has_no_execution_or_secret_return_value(tmp_path):
    token = secrets.token_hex(32)
    source = tmp_path / "synthetic.ex5"
    source.write_bytes(b"TEST ARTIFACT ONLY")
    result = provision_native_agent(tmp_path / "terminal", "a", "s", 123, "Fixture",
                                    token, 12345, ["GOLD.a", "EURUSD"], source)
    preset = Path(result["preset_path"]).read_text(encoding="utf-16")
    config = Path(result["config_path"]).read_text(encoding="utf-16")
    assert "SymbolsCsv=GOLD.a,EURUSD" in preset
    assert "PermitDemoExecution=false" in preset
    assert "Enabled=1" in config and "AllowLiveTrading=0" in config
    assert "AllowDllImport=0" in config
    assert "Password" not in preset + config
    assert token not in str(result)
    assert Path(result["expert_path"]).read_bytes() == source.read_bytes()


@pytest.mark.parametrize("symbol", ["EURUSD\nPermitDemoExecution=true", "../../unsafe", "EURUSD,GBPUSD"])
def test_provision_rejects_injected_settings_before_writing(tmp_path, symbol):
    source = tmp_path / "synthetic.ex5"
    source.write_bytes(b"TEST ARTIFACT ONLY")
    with pytest.raises(ValueError):
        provision_native_agent(tmp_path / "terminal", "a", "s", 123, "Fixture",
                               secrets.token_hex(32), 12345, [symbol], source)
    assert not (tmp_path / "terminal").exists()
 
