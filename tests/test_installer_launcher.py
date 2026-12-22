from __future__ import annotations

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
