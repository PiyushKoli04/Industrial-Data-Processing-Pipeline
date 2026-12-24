from __future__ import annotations

import json
import os
from pathlib import Path

from installer import launcher, stop


def test_free_port_is_available():
    port = launcher.free_port(0)
    assert isinstance(port, int)
    assert 0 < port < 65536


def test_load_env_file_does_not_override_existing(tmp_path, monkeypatch):
    env_file = tmp_path / "config.env"
    env_file.write_text(
        "# comment\nDATA_DIR=D:\\Docs\nOCR_BACKEND=tesseract\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DATA_DIR", "existing")

    launcher.load_env_file(env_file)

    assert os.environ["DATA_DIR"] == "existing"
    assert os.environ["OCR_BACKEND"] == "tesseract"


def test_configure_environment_creates_offline_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(launcher.sys, "dont_write_bytecode", False)
    for key in (
        "DATA_DIR",
        "APP_MODE",
        "SCHEMA_SUGGESTER",
        "HOSTED_LLM_ENABLED",
        "ML_ENABLED",
        "HF_HUB_OFFLINE",
        "PYTHONDONTWRITEBYTECODE",
    ):
        monkeypatch.delenv(key, raising=False)

    paths = launcher.configure_environment()

    assert paths["runtime"] == tmp_path / "DocuSheet"
    assert paths["data"].is_dir()
    assert paths["logs"].is_dir()
    assert os.environ["APP_MODE"] == "offline"
    assert os.environ["SCHEMA_SUGGESTER"] == "rules"
    assert os.environ["HOSTED_LLM_ENABLED"] == "false"
    assert os.environ["HF_HUB_OFFLINE"] == "1"
    assert os.environ["PYTHONDONTWRITEBYTECODE"] == "1"
    assert launcher.sys.dont_write_bytecode is True
    assert Path(os.environ["DATA_DIR"]) == paths["data"]


def test_state_round_trip(tmp_path, monkeypatch):
    state_file = tmp_path / "server.json"
    monkeypatch.setattr(os, "getpid", lambda: 4242)

    launcher.write_state(state_file, 8765)
    state = launcher.read_state(state_file)

    assert state["pid"] == 4242
    assert state["port"] == 8765
    assert state["url"] == "http://127.0.0.1:8765/"

    launcher.remove_state_if_ours(state_file)
    assert not state_file.exists()


def test_read_state_ignores_invalid_json(tmp_path):
    state_file = tmp_path / "server.json"
    state_file.write_text("not json", encoding="utf-8")
    assert launcher.read_state(state_file) == {}


def test_remove_state_if_ours_ignores_bad_pid(tmp_path):
    state_file = tmp_path / "server.json"
    state_file.write_text('{"pid": "not-a-number"}', encoding="utf-8")
    launcher.remove_state_if_ours(state_file)
    assert state_file.exists()


def test_remove_state_if_ours_keeps_other_process(tmp_path, monkeypatch):
    state_file = tmp_path / "server.json"
    monkeypatch.setattr(os, "getpid", lambda: 4242)
    launcher.write_state(state_file, 8765)
    monkeypatch.setattr(os, "getpid", lambda: 9999)
    launcher.remove_state_if_ours(state_file)
    assert state_file.exists()


def test_open_browser_skipped_when_disabled(monkeypatch):
    calls = []
    monkeypatch.setenv("DOCUSHEET_NO_BROWSER", "1")
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls.append(url))
    launcher.open_browser("http://127.0.0.1:8765/")
    assert calls == []


def test_stop_server_without_state_is_safe(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert stop.stop_server() == 0


def _write_server_state(
    tmp_path,
    monkeypatch,
    *,
    pid: int = 424242,
    port: int = 54321,
) -> Path:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    state_file = tmp_path / "DocuSheet" / "run" / "server.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps({"pid": pid, "port": port}),
        encoding="utf-8",
    )
    return state_file


class _FakeResponse:
    def __init__(self, payload: bytes, status: int = 200):
        self.status = status
        self._payload = payload
        self.closed = False

    def read(self) -> bytes:
        return self._payload

    def close(self) -> None:
        self.closed = True


class _FakeOpener:
    def __init__(self, response=None, error: Exception | None = None):
        self.response = response
        self.error = error
        self.urls: list[str] = []
        self.timeouts: list[float | None] = []

    def open(self, url: str, timeout: float | None = None):
        self.urls.append(url)
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        return self.response


def test_is_docusheet_server_checks_loopback_healthz(monkeypatch):
    response = _FakeResponse(b'{"status": "ok"}')
    opener = _FakeOpener(response=response)
    monkeypatch.setattr(
        stop.urllib.request,
        "build_opener",
        lambda *args, **kwargs: opener,
    )

    assert stop._is_docusheet_server(8765) is True
    assert opener.urls == ["http://127.0.0.1:8765/healthz"]
    assert opener.timeouts == [1.5]
    assert response.closed is True


def test_is_docusheet_server_rejects_non_docusheet_responses(monkeypatch):
    cases = [
        _FakeOpener(_FakeResponse(b'{"status": "ok"}', status=500)),
        _FakeOpener(_FakeResponse(b'{"status": "error"}')),
        _FakeOpener(_FakeResponse(b"not json")),
        _FakeOpener(error=OSError("connection refused")),
    ]
    for opener in cases:
        monkeypatch.setattr(
            stop.urllib.request,
            "build_opener",
            lambda *args, _opener=opener, **kwargs: _opener,
        )
        assert stop._is_docusheet_server(8765) is False

    assert stop._is_docusheet_server(0) is False
    assert stop._is_docusheet_server(70000) is False


def test_stop_server_does_not_kill_unverified_pid(tmp_path, monkeypatch):
    state_file = _write_server_state(tmp_path, monkeypatch)
    checked_ports: list[int] = []
    launched: list[object] = []

    monkeypatch.setattr(
        stop,
        "_is_docusheet_server",
        lambda port, timeout=1.5: checked_ports.append(port) or False,
    )
    monkeypatch.setattr(
        stop.subprocess,
        "run",
        lambda *args, **kwargs: launched.append((args, kwargs)),
    )
    monkeypatch.setattr(
        stop.os,
        "kill",
        lambda *args, **kwargs: launched.append((args, kwargs)),
    )

    assert stop.stop_server() == 0
    assert checked_ports == [54321]
    assert launched == []
    assert not state_file.exists()


def test_stop_server_kills_verified_docusheet_server(tmp_path, monkeypatch):
    state_file = _write_server_state(tmp_path, monkeypatch)
    launched: list[tuple[tuple, dict]] = []

    monkeypatch.setattr(
        stop,
        "_is_docusheet_server",
        lambda port, timeout=1.5: port == 54321,
    )
    monkeypatch.setattr(stop.os, "name", "nt")
    monkeypatch.setattr(
        stop.subprocess,
        "run",
        lambda *args, **kwargs: launched.append((args, kwargs)),
    )

    assert stop.stop_server() == 0
    assert len(launched) == 1
    args, kwargs = launched[0]
    assert args == (["taskkill", "/PID", "424242", "/T", "/F"],)
    assert kwargs["check"] is False
    assert not state_file.exists()
