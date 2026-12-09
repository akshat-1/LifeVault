from __future__ import annotations

from app.config import load_settings, self_check


def test_environment_self_check_passes():
    self_check()  # SQLite >= 3.35, FTS5, Connection.deserialize


def test_defaults_are_loopback_and_out_of_repo(monkeypatch, tmp_path):
    monkeypatch.delenv("LIFEVAULT_HOST", raising=False)
    monkeypatch.setenv("LIFEVAULT_DATA_DIR", str(tmp_path))
    s = load_settings()
    assert s.host == "127.0.0.1"
    assert s.data_dir == tmp_path
    assert s.attachment_limit_bytes == 25 * 1024 * 1024
    assert s.mirror_path == tmp_path / "vault.pvault"


def test_platform_data_dir_when_unset(monkeypatch):
    monkeypatch.delenv("LIFEVAULT_DATA_DIR", raising=False)
    assert "lifevault" in str(load_settings().data_dir).lower()
