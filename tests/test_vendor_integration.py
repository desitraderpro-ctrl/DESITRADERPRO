import io
import json
import os
import zipfile

import pytest

from desitraderpro.vendor_policy import (
    WEBSITES,
    is_dashboard_url,
    navigation_kind,
    public_https_host,
)


@pytest.mark.parametrize("value", [
    "http://heatcharting.com", "https://heatcharting.com.evil.local",
    "javascript:alert(1)", "file:///C:/private", "https://localhost",
    "https://127.0.0.1", "https://[::1]", "https://2130706433",
    "https://user:password@heatcharting.com", "https://heatcharting.com:8765",
    "https://private.internal", "https://heatcharting.com:invalid",
    "https://127.000.000.001", "https://0x7f.0.0.1", "https://127.1",
])
def test_unsafe_navigation_is_blocked(value):
    assert public_https_host(value) is None


def test_vendor_hosts_are_precise_and_isolated():
    heat, trad = WEBSITES["heatcharting"], WEBSITES["tradfye"]
    assert navigation_kind(heat, "https://heatcharting.com/chart") == "vendor"
    assert navigation_kind(heat, "https://www.heatcharting.com/") == "vendor"
    assert navigation_kind(heat, "https://accounts.google.com/") == "authentication"
    assert navigation_kind(trad, "https://accounts.google.com/") == "external"
    assert navigation_kind(heat, "https://tradfye.com/") == "blocked"
    assert navigation_kind(trad, "https://heatcharting.com/") == "blocked"
    assert navigation_kind(heat, "https://heatcharting.com.evil.com/") == "external"
    assert navigation_kind(heat, "https://other.com/?token=sensitive") == "external"


def test_bridge_origin_is_exact():
    assert is_dashboard_url("http://127.0.0.1:8765/")
    assert is_dashboard_url("http://127.0.0.1:8765/api/v1")
    for value in ("https://heatcharting.com", "http://localhost:8765",
                  "http://127.0.0.1:8877", "http://127.0.0.1:bad",
                  "http://user@127.0.0.1:8765", "https://127.0.0.1:8765"):
        assert not is_dashboard_url(value)


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI and ACL integration")
def test_sessions_are_sealed_isolated_and_recover_crash_leftovers(tmp_path):
    from desitraderpro.vendor_sessions import SecureSessionManager

    heat = SecureSessionManager(tmp_path, "heatcharting")
    trad = SecureSessionManager(tmp_path, "tradfye")
    heat.restore().joinpath("fixture-state").write_bytes(b"synthetic-heat-session-marker")
    trad.restore().joinpath("fixture-state").write_bytes(b"synthetic-trad-session-marker")
    heat.seal()
    trad.seal()
    assert not heat.live.exists() and not trad.live.exists()
    assert b"synthetic-heat-session-marker" not in heat.sealed.read_bytes()
    assert b"synthetic-trad-session-marker" not in trad.sealed.read_bytes()
    assert heat.restore().joinpath("fixture-state").read_bytes() == b"synthetic-heat-session-marker"
    assert trad.restore().joinpath("fixture-state").read_bytes() == b"synthetic-trad-session-marker"
    heat.live.joinpath("fixture-state").write_bytes(b"newer-crash-recovery-state")
    assert heat.restore().joinpath("fixture-state").read_bytes() == b"newer-crash-recovery-state"


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_invalid_archive_cannot_escape_browser_directory(tmp_path):
    from desitraderpro.security import dpapi
    from desitraderpro.vendor_sessions import SecureSessionManager

    session = SecureSessionManager(tmp_path, "tradfye")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../../escape", "fixture")
    session.sealed.write_bytes(dpapi(buffer.getvalue()))
    with pytest.raises(RuntimeError, match="Invalid protected browser state"):
        session.restore()
    assert not tmp_path.joinpath("escape").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows MAX_PATH and DPAPI")
def test_session_restore_handles_staging_path_over_max_path(tmp_path):
    from desitraderpro.security import dpapi
    from desitraderpro.vendor_sessions import SecureSessionManager, extended_windows_path

    session = SecureSessionManager(tmp_path, "heatcharting")
    relative_length = 258 - len(str(session.live)) - 1
    assert 7 < relative_length < 250
    filename = "x" * (relative_length - 6) + "/state"
    assert len(str(session.live / filename)) == 258
    assert len(str(session.directory / "restoring" / filename)) > 260
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(filename, b"owned-long-path-fixture")
    session.sealed.write_bytes(dpapi(buffer.getvalue()))
    restored = session.restore()
    assert extended_windows_path(restored / filename).read_bytes() == b"owned-long-path-fixture"
    session.seal()
    assert not session.live.exists()
    assert extended_windows_path(session.restore() / filename).read_bytes() == b"owned-long-path-fixture"


def test_browser_logs_cannot_receive_vendor_page_text(caplog):
    pytest.importorskip("PySide6")
    from desitraderpro.vendor_browser import record

    with caplog.at_level("INFO", logger="desitraderpro.vendor_browser"):
        record(WEBSITES["tradfye"], "load_failed", -202)
    event = json.loads(caplog.records[-1].message)
    assert event["vendor"] == "tradfye" and event["event"] == "load_failed"
    assert event["code"] == -202
    assert "https://" not in caplog.text
