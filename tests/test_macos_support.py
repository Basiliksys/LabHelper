import io
import json
import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from labdefense import audio_capture, config, main, stealth_hud, updater


def test_get_base_dir_darwin_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    base = config._get_base_dir()
    assert base == Path.home() / "Library" / "Application Support" / "LabDefense"


def test_apply_window_stealth_darwin(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    ns_window = MagicMock()
    ns_view = MagicMock()
    ns_view.window.return_value = ns_window
    fake_objc = types.SimpleNamespace(objc_object=MagicMock(return_value=ns_view))
    fake_widget = MagicMock()
    fake_widget.winId.return_value = 12345

    with patch.dict(sys.modules, {"objc": fake_objc}):
        assert stealth_hud.apply_window_stealth(fake_widget, enable=True) is True
        ns_window.setSharingType_.assert_called_with(0)
        ns_window.setCollectionBehavior_.assert_called_with((1 << 0) | (1 << 8))

        assert stealth_hud.apply_window_stealth(fake_widget, enable=False) is True
        ns_window.setSharingType_.assert_called_with(1)


def test_to_pynput_hotkey_conversions():
    assert main.LabDefenseApp._to_pynput_hotkey("ctrl+shift+h") == "<ctrl>+<shift>+h"
    assert main.LabDefenseApp._to_pynput_hotkey("ctrl+shift+space") == "<ctrl>+<shift>+<space>"
    assert main.LabDefenseApp._to_pynput_hotkey("cmd+option+d") == "<cmd>+<alt>+d"


def test_check_for_update_selects_dmg_on_darwin():
    payload = {
        "tag_name": "v9.9.9",
        "html_url": "https://github.com/Basiliksys/LabHelper/releases/tag/v9.9.9",
        "assets": [
            {"name": "LabDefense.exe", "browser_download_url": "https://example.com/LabDefense.exe", "size": 100},
            {"name": "LabDefense-macos-arm64.dmg", "browser_download_url": "https://example.com/LabDefense-macos-arm64.dmg", "size": 200},
        ],
    }
    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.read.return_value = json.dumps(payload).encode("utf-8")
    fake_resp.__enter__.return_value = fake_resp
    fake_resp.__exit__.return_value = False

    with patch("urllib.request.urlopen", return_value=fake_resp):
        rel = updater.check_for_update(current_version="1.0.0", platform="darwin")

    assert rel is not None
    assert rel.exe_url == "https://example.com/LabDefense-macos-arm64.dmg"
    assert rel.exe_size == 200


def test_sounddevice_device_filtering_and_stream_adapter():
    fake_devices = [
        {"index": 0, "name": "MacBook Pro Microphone", "max_input_channels": 1, "default_samplerate": 48000},
        {"index": 1, "name": "BlackHole 2ch", "max_input_channels": 2, "default_samplerate": 48000},
        {"index": 2, "name": "MacBook Pro Speakers", "max_input_channels": 0, "default_samplerate": 48000},
    ]
    mics = audio_capture._sd_input_devices(fake_devices)
    assert list(mics.keys()) == ["MacBook Pro Microphone"]
    assert mics["MacBook Pro Microphone"]["index"] == 0

    lb = audio_capture._sd_loopback_device(fake_devices)
    assert lb is not None
    assert lb["name"] == "BlackHole 2ch"
    assert lb["index"] == 1

    fake_stream = MagicMock()
    fake_sd = types.SimpleNamespace(InputStream=MagicMock(return_value=fake_stream))
    with patch.object(audio_capture, "sd", fake_sd):
        adapter = audio_capture._SoundDeviceStreamAdapter(device_index=0, rate=48000, channels=1)
        adapter._callback(b"\x01\x00" * 4, 4, None, None)
        assert adapter.get_read_available() == 4
        assert adapter.read(4) == b"\x01\x00" * 4
        assert adapter.get_read_available() == 0
        adapter.close()
        fake_stream.stop.assert_called_once()
        fake_stream.close.assert_called_once()
