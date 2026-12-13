"""
Tests for the security/bug fixes. No Razer hardware or driver needed:
devices and HID handles are faked.

    pip install -e ".[dev]"
    pytest
"""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from service import api
from service import macro_manager as mm
from service.hid_layer.protocol import RazerReport
from service.hid_layer.transport import HIDTransport


# ── Fakes ─────────────────────────────────────────────────────────────────────

class FakeDevice:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("set_"):
            def _call(*a, **kw):
                self.calls.append(name)
                return self.ok
            return _call
        raise AttributeError(name)

    def get_device_info(self):
        return {"serial": "S1", "product": "Fake"}


class FakeManager:
    def __init__(self, dev):
        self.dev = dev

    def get_device(self, serial):
        return self.dev if serial == "S1" else None

    def list_devices(self):
        return [self.dev.get_device_info()]


class FakeMacros:
    def __init__(self):
        self.table = {}

    def get_all(self):
        return dict(self.table)

    def set_macro(self, key, seq, mode, interval, timing):
        self.table[key] = {"sequence": seq, "mode": mode}

    def delete_macro(self, key):
        self.table.pop(key, None)


@pytest.fixture
def client():
    dev = FakeDevice()
    api.set_manager(FakeManager(dev))
    api.set_macro_manager(FakeMacros())
    c = TestClient(api.app, base_url="http://127.0.0.1:8083")
    c.dev = dev
    return c


H = {"X-Synapless": "1"}


# ── API: DNS rebinding / CSRF protection ──────────────────────────────────────

def test_foreign_host_rejected(client):
    # A rebinding page resolves evil.example to 127.0.0.1 but the browser still
    # sends Host: evil.example.
    r = client.get("/api/v1/macros", headers={"Host": "evil.example:8083"})
    assert r.status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1:8083", "localhost:8083", "localhost", "127.0.0.1"])
def test_local_hosts_allowed(client, host):
    assert client.get("/api/v1/macros", headers={"Host": host}).status_code == 200


def test_change_without_header_rejected(client):
    # A cross-site form/fetch can POST without a body, but can't add the header.
    r = client.post("/api/v1/devices/S1/lighting/spectrum")
    assert r.status_code == 403
    assert client.dev.calls == []
    r = client.put("/api/v1/macros/q", json={"sequence": "a", "mode": "once"})
    assert r.status_code == 403


def test_change_with_header_allowed(client):
    r = client.post("/api/v1/devices/S1/lighting/spectrum", headers=H)
    assert r.status_code == 200 and client.dev.calls == ["set_spectrum_effect"]


def test_reads_need_no_header(client):
    assert client.get("/api/v1/devices").status_code == 200


# ── API: errors are reported ──────────────────────────────────────────────────

def test_failed_device_write_is_an_error(client):
    client.dev.ok = False
    r = client.post("/api/v1/devices/S1/lighting/static", json={"r": 1, "g": 2, "b": 3}, headers=H)
    assert r.status_code == 502


def test_unknown_macro_key_name_rejected(client):
    r = client.put("/api/v1/macros/q", json={"sequence": "ctrl+f13x", "mode": "once"}, headers=H)
    assert r.status_code == 422
    assert "Unknown key" in r.text


def test_keyrow_too_long_rejected(client):
    r = client.post("/api/v1/devices/S1/lighting/keyrow",
                    json={"row": 0, "start_col": 0, "colors": [[1, 2, 3]] * 26}, headers=H)
    assert r.status_code == 422


def test_starlight_speed_validated(client):
    r = client.post("/api/v1/devices/S1/lighting/starlight/random?speed=99", headers=H)
    assert r.status_code == 422


# ── Macro sequence validation / parsing ───────────────────────────────────────

@pytest.mark.parametrize("seq", [
    "ctrl+c", "ctrl+c, ctrl+v", "f5:80, enter", "comma, colon, plus",
    "media_play_pause", "win+r", "f20", "A",
])
def test_valid_sequences(seq):
    assert mm.validate_sequence(seq) is None


@pytest.mark.parametrize("seq,needle", [
    ("", "empty"), ("ctrl+", "Empty key"), ("f13x", "Unknown key"), ("hello", "Unknown key"),
])
def test_invalid_sequences(seq, needle):
    assert needle.lower() in mm.validate_sequence(seq).lower()


def test_parse_key_names():
    assert mm._parse_key("comma") == ","
    assert mm._parse_key("plus") == "+"
    assert mm._parse_key("nonsense") is None  # used to become a bogus KeyCode


# ── Macro engine: no orphaned loops on fast double presses ────────────────────

def test_toggle_double_press_does_not_orphan_loop(monkeypatch):
    sent = []
    monkeypatch.setattr(mm, "_send", lambda seq: sent.append(seq))
    m = mm.MacroManager(persist=False)
    m.replace_all({"q": {"sequence": "a", "mode": "toggle", "interval_ms": 10}})

    # Many simultaneous presses: each toggles; an even number must end stopped.
    threads = [threading.Thread(target=m._on_press, args=("q",)) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    time.sleep(0.05)
    assert m._threads == {} and m._active == set()
    count = len(sent)
    time.sleep(0.1)
    assert len(sent) == count, "a macro loop kept running after toggling off"


def test_replace_all_stops_removed_macros(monkeypatch):
    monkeypatch.setattr(mm, "_send", lambda seq: None)
    m = mm.MacroManager(persist=False)
    m.replace_all({"q": {"sequence": "a", "mode": "hold", "interval_ms": 10}})
    m._on_press("q")
    assert "q" in m._threads
    assert m.replace_all({}) is True
    assert m._threads == {}
    assert m.replace_all({}) is False  # unchanged table


def test_agent_mode_never_writes(monkeypatch, tmp_path):
    monkeypatch.setattr(mm, "MACRO_FILE", tmp_path / "macros.json")
    m = mm.MacroManager(persist=False)
    m.set_macro("q", "a", "once")
    assert not (tmp_path / "macros.json").exists()


# ── HID transport: requests can't interleave ──────────────────────────────────

class SlowHid:
    """Answers get_feature_report with whatever was last sent, slowly."""
    def __init__(self):
        self.last = None

    def send_feature_report(self, buf):
        self.last = bytes(buf)
        time.sleep(0.01)  # widen the race window
        return len(buf)

    def get_feature_report(self, report_id, size):
        return self.last


def test_transport_serializes_requests():
    t = HIDTransport(0x1532, 0x0244)
    t._device = SlowHid()
    results = {}

    def ask(cid):
        resp = t.send(RazerReport(command_class=0x00, command_id=cid, data_size=1))
        results[cid] = resp.command_id

    threads = [threading.Thread(target=ask, args=(cid,)) for cid in (0x81, 0x82, 0x83, 0x84)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert results == {0x81: 0x81, 0x82: 0x82, 0x83: 0x83, 0x84: 0x84}


# ── driver_install: test-signing detection ────────────────────────────────────

def test_testsigning_detection(monkeypatch):
    from service import driver_install as di

    class R:
        def __init__(self, out):
            self.stdout = out

    monkeypatch.setattr(di, "_run", lambda args: R("nx  OptIn\nbootmenupolicy  Standard\nhypervisorlaunchtype  Auto\nflag  Yes\n"))
    assert di._is_test_signing_on() is False  # "yes" elsewhere used to count
    monkeypatch.setattr(di, "_run", lambda args: R("testsigning  Yes\n"))
    assert di._is_test_signing_on() is True
