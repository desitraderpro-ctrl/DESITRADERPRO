"""Exercise real local bridge IO with synthetic identities only."""

import secrets
import time
from pathlib import Path

from desitraderpro.bridge import NativeProtocol, provision_native_agent


def protocol():
    return NativeProtocol("a", "s", 123, "Fixture", secrets.token_urlsafe(48), ["GOLD.a"])


def wait_until(condition):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    assert condition()


def test_sandbox_bridge_reads_partial_frames_rotates_and_subscribes(tmp_path):
    from desitraderpro.bridge import SandboxBridge

    p = protocol()
    directory = tmp_path / "session"
    bridge = SandboxBridge(p, directory)
    aid, sid, login, server = p.identity
    hello = f"HELLO|{p.token}|{aid}|{sid}|{login}|{server}\n".encode()
    heartbeat = f"HEARTBEAT|{p.token}|{aid}|{sid}|0|0\n".encode()
    first = directory / "events-000000.bin"
    bridge.start()
    try:
        first.write_bytes(hello[:10])
        time.sleep(0.06)
        assert not p.authenticated
        with first.open("ab") as stream:
            stream.write(hello[10:] + heartbeat)
        wait_until(lambda: p.health()["status"] == "CONNECTED")
        assert bridge.health()["transport"] == "MQL5_FILE_SANDBOX"
        bridge.subscribe(["EURUSD"])
        assert (directory / "subscriptions.txt").read_text().endswith("|EURUSD\n")
        second = directory / "events-000001.bin"
        second.write_bytes(heartbeat)
        wait_until(lambda: not first.exists())
    finally:
        bridge.close()
    assert not p.authenticated
    assert not list(directory.glob("events-*.bin"))


def test_sandbox_bridge_rejects_wrong_token(tmp_path):
    from desitraderpro.bridge import SandboxBridge

    p = protocol()
    bridge = SandboxBridge(p, tmp_path / "session")
    (bridge.directory / "events-000000.bin").write_bytes(b"HELLO|wrong|a|s|123|Fixture\n")
    bridge.start()
    try:
        wait_until(lambda: bridge.stop.is_set())
        assert p.last_error == "AUTHENTICATION_FAILED"
        assert not p.authenticated
    finally:
        bridge.close()


def test_sandbox_timeout_requests_authenticated_reconnect_and_recovers(tmp_path):
    from desitraderpro.bridge import SandboxBridge

    p = protocol()
    bridge = SandboxBridge(p, tmp_path / 'SIMULATED-session')
    aid, sid, login, server = p.identity
    hello = f'HELLO|{p.token}|{aid}|{sid}|{login}|{server}\n'.encode()
    heartbeat = f'HEARTBEAT|{p.token}|{aid}|{sid}|0|0\n'.encode()
    events = bridge.directory / 'events-000000.bin'
    events.write_bytes(hello + heartbeat)
    bridge.start()
    try:
        wait_until(lambda: p.health()['status'] == 'CONNECTED' and (bridge.directory / 'acknowledgement.txt').exists())
        p.last_seen = time.monotonic() - 11
        wait_until(lambda: bridge.reconnect_requested)
        assert not p.authenticated
        assert not (bridge.directory / 'acknowledgement.txt').exists()
        assert (bridge.directory / 'subscriptions.txt').read_text() == f'RECONNECT|{p.token}|{aid}|{sid}|1\n'
        with events.open('ab') as stream:
            stream.write(heartbeat)
        wait_until(lambda: bridge.position == events.stat().st_size)
        assert not bridge.stop.is_set() and not p.authenticated
        with events.open('ab') as stream:
            stream.write(hello + heartbeat)
        wait_until(lambda: p.health()['status'] == 'CONNECTED' and not bridge.reconnect_requested)
        wait_until(lambda: (bridge.directory / 'subscriptions.txt').read_text().startswith('SUBSCRIBE|'))
    finally:
        bridge.close()


def test_late_native_market_messages_do_not_stop_the_file_reader(tmp_path):
    from desitraderpro.bridge import SandboxBridge

    p = protocol()
    bridge = SandboxBridge(p, tmp_path / "session")
    header = f"{p.token}|a|s"
    old = int(time.time()) - 30
    frames = [
        f"HELLO|{header}|123|Fixture",
        f"CLOCK|{header}|{old + 7200}|{old}",
        f"BOOK|{header}|GOLD.a|1|{old * 1000}|EMPTY|SNAPSHOT|",
        f"HEARTBEAT|{header}|0|0",
    ]
    (bridge.directory / "events-000000.bin").write_text("\n".join(frames) + "\n", encoding="utf8")
    bridge.start()
    try:
        wait_until(lambda: bridge.health()["status"] == "CONNECTED")
        assert p.last_error is None and p.last_clock is None
        assert p.sequence_counters["clock_not_current"] == p.sequence_counters["stale_book"] == 1
    finally:
        bridge.close()


def test_file_reader_pauses_when_the_native_event_queue_is_full(tmp_path):
    from desitraderpro.bridge import SandboxBridge

    p = NativeProtocol("a", "s", 123, "Fixture", secrets.token_urlsafe(48), ["GOLD.a"], capacity=2)
    bridge = SandboxBridge(p, tmp_path / "session")
    header = f"{p.token}|a|s"
    frames = [f"HELLO|{header}|123|Fixture"] + [f"HEARTBEAT|{header}|{n}|0" for n in range(12)]
    (bridge.directory / "events-000000.bin").write_text("\n".join(frames) + "\n", encoding="utf8")
    bridge.start()
    try:
        wait_until(p.events.full)
        assert not bridge.stop.is_set()
        assert p.events.get(timeout=2)["kind"] == "registered"
        assert [p.events.get(timeout=2)["payload"]["sequence"] for _ in range(12)] == list(range(12))
        assert not p.overflowed
    finally:
        bridge.close()


def test_bridge_command_publish_retries_windows_sharing_conflict(tmp_path, monkeypatch):
    from desitraderpro import bridge as module

    original = module.os.replace
    collisions = []

    def briefly_busy(source, destination):
        if not collisions and destination.name == "subscriptions.txt":
            collisions.append(destination.name)
            raise PermissionError("sharing violation")
        original(source, destination)

    monkeypatch.setattr(module.os, "replace", briefly_busy)
    p = protocol()
    bridge = module.SandboxBridge(p, tmp_path / "session")
    try:
        assert collisions == ["subscriptions.txt"]
        assert (bridge.directory / "subscriptions.txt").read_text().endswith("|GOLD.a\n")
    finally:
        bridge.close()


def test_file_collector_provision_uses_real_startup_preset_directory(tmp_path):
    source = tmp_path / "collector.ex5"
    source.write_bytes(b"synthetic compiled fixture")
    result = provision_native_agent(
        tmp_path / "terminal",
        "a",
        "s",
        123,
        "Fixture",
        secrets.token_urlsafe(48),
        0,
        ["EURUSD"],
        agent_source=source,
        transport="FILES",
    )
    assert Path(result["preset_path"]).relative_to(tmp_path / "terminal").parts[:2] == (
        "MQL5",
        "Presets",
    )
    preset = Path(result["preset_path"]).read_text(encoding="utf-16")
    config = Path(result["config_path"]).read_text(encoding="utf-16")
    assert "UseFileSandbox=true" in preset
    assert "AllowLiveTrading=0" in config and "Enabled=1" in config
    assert result["socket_allowlist_required"] is False
