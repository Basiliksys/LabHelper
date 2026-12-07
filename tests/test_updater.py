import io
import json
import urllib.request
from pathlib import Path

import pytest

from labdefense import updater


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._buf = io.BytesIO(body)
        self.status = status
        self.headers = {"Content-Length": str(len(body))}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_version_parsing_and_comparison():
    assert updater.parse_version("v1.2.3") == (1, 2, 3)
    assert updater.parse_version("1.1") == (1, 1)
    assert updater.is_newer_version("v1.2.0", "1.1.1") is True
    assert updater.is_newer_version("v1.1.1", "1.1.1") is False
    assert updater.is_newer_version("v1.1.0", "1.1.1") is False


def test_check_for_update_returns_release_info(monkeypatch):
    payload = json.dumps(
        {
            "tag_name": "v1.2.0",
            "html_url": "https://github.com/Basiliksys/LabHelper/releases/tag/v1.2.0",
            "assets": [
                {
                    "name": "LabDefense.exe",
                    "browser_download_url": "https://example.com/LabDefense.exe",
                    "size": 12345,
                }
            ],
        }
    ).encode("utf-8")

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, **kwargs: _FakeResponse(payload))
    rel = updater.check_for_update(current_version="1.1.1")
    assert rel is not None
    assert rel.version == "1.2.0"
    assert rel.tag == "v1.2.0"
    assert rel.exe_url == "https://example.com/LabDefense.exe"
    assert rel.exe_size == 12345

    assert updater.check_for_update(current_version="1.2.0") is None


def test_download_update_validates_mz_header(tmp_path, monkeypatch):
    rel = updater.ReleaseInfo(
        version="1.2.0",
        tag="v1.2.0",
        html_url="https://example.com",
        exe_url="https://example.com/LabDefense.exe",
        exe_size=6,
    )
    progress = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, **kwargs: _FakeResponse(b"MZ1234"))
    out = updater.download_update(rel, tmp_path / "LabDefense.exe.new", on_progress=progress.append)
    assert out.exists()
    assert out.read_bytes() == b"MZ1234"
    assert progress[-1] == 100

    # Invalid binary should be rejected and deleted
    bad_dest = tmp_path / "bad.exe"
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, **kwargs: _FakeResponse(b"<html>err</html>"))
    with pytest.raises(ValueError):
        updater.download_update(rel, bad_dest)
    assert not bad_dest.exists()


def test_apply_windows_exe_update_generates_safe_script_and_clean_env(tmp_path, monkeypatch):
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "C:/temp/_MEI123")
    monkeypatch.setenv("_MEIPASS2", "C:/temp/_MEI123")

    captured = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(updater.subprocess, "Popen", fake_popen)

    current_exe = tmp_path / "LabDefense.exe"
    new_exe = tmp_path / "LabDefense.exe.new"
    current_exe.write_bytes(b"MZold")
    new_exe.write_bytes(b"MZnew")

    ok = updater.apply_windows_exe_update(new_exe, current_exe_path=current_exe, pid=424242)
    assert ok is True
    assert captured["cmd"][:2] == ["cmd", "/c"]
    bat_path = Path(captured["cmd"][2])
    assert bat_path.exists()
    script_text = bat_path.read_text(encoding="utf-8")
    bat_path.unlink()

    assert "chcp 65001" in script_text
    assert "ping -n 2 127.0.0.1" in script_text
    assert "move /Y" in script_text
    assert "timeout" not in script_text

    env = captured["kwargs"]["env"]
    assert "_PYI_APPLICATION_HOME_DIR" not in env
    assert "_MEIPASS2" not in env
