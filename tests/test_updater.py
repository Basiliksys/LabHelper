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

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=5.0: _FakeResponse(payload))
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
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60.0: _FakeResponse(b"MZ1234"))
    out = updater.download_update(rel, tmp_path / "LabDefense.exe.new", on_progress=progress.append)
    assert out.exists()
    assert out.read_bytes() == b"MZ1234"
    assert progress[-1] == 100

    # Invalid binary should be rejected and deleted
    bad_dest = tmp_path / "bad.exe"
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60.0: _FakeResponse(b"<html>err</html>"))
    with pytest.raises(ValueError):
        updater.download_update(rel, bad_dest)
    assert not bad_dest.exists()
