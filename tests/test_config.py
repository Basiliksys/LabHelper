import json
import sys
from pathlib import Path
from labdefense import config as cfg_mod
from labdefense.config import (
    DEPRECATED_MODEL_MAP,
    SUPPORTED_MODELS,
    normalize_model_name,
    upsert_lab_profile,
)


def test_model_normalization_preserves_current_and_migrates_deprecated():
    for model_id in SUPPORTED_MODELS:
        assert normalize_model_name(model_id) == model_id
    for dep, target in DEPRECATED_MODEL_MAP.items():
        assert normalize_model_name(dep) == target
    assert normalize_model_name("") == "gemini-3.5-flash-lite"
    assert normalize_model_name(None) == "gemini-3.5-flash-lite"


def test_upsert_lab_profile_deduplicates_and_caps():
    profiles = upsert_lab_profile([], "C:/Labs/Lab1", "C:/Labs/Lab1/rep.docx", name="ЛР1")
    assert len(profiles) == 1
    assert profiles[0]["name"] == "ЛР1"

    profiles = upsert_lab_profile(profiles, "C:/Labs/Lab2", "", name="ЛР2")
    assert len(profiles) == 2
    assert profiles[0]["name"] == "ЛР2"

    # Updating Lab1 moves it to the top without creating duplicates
    profiles = upsert_lab_profile(profiles, "C:/Labs/Lab1", "C:/Labs/Lab1/rep.docx", name="ЛР1")
    assert len(profiles) == 2
    assert profiles[0]["name"] == "ЛР1"


def test_save_and_migrate_api_key_out_of_config_json(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    env_file = tmp_path / ".env"
    stored = {}

    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(cfg_mod, "ENV_FILE", env_file)
    monkeypatch.setattr(cfg_mod, "get_stored_api_key", lambda: stored.get("key", ""))
    monkeypatch.setattr(cfg_mod, "set_stored_api_key", lambda k: stored.__setitem__("key", k) or True)

    # Simulate legacy config.json containing a plaintext API key
    cfg_file.write_text(
        json.dumps({"gemini_api_key": "SECRET_KEY_123", "gemini_model": "gemini-3.5-flash-lite"}),
        encoding="utf-8",
    )

    loaded = cfg_mod.load_config()
    assert loaded["gemini_api_key"] == "SECRET_KEY_123"
    assert stored["key"] == "SECRET_KEY_123"

    # config.json must no longer contain gemini_api_key
    on_disk = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert "gemini_api_key" not in on_disk

    # Saving config also must not write gemini_api_key to disk
    loaded["gemini_api_key"] = "NEW_SECRET_456"
    cfg_mod.save_config(loaded)
    on_disk2 = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert "gemini_api_key" not in on_disk2
    assert stored["key"] == "NEW_SECRET_456"


def test_get_base_dir_handles_frozen_and_source_modes(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    expected_repo_root = Path(cfg_mod.__file__).resolve().parent.parent
    assert cfg_mod._get_base_dir() == expected_repo_root

    appdata_dir = tmp_path / "AppData" / "Roaming"
    monkeypatch.setenv("APPDATA", str(appdata_dir))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert cfg_mod._get_base_dir() == appdata_dir / "LabDefense"


def test_migrate_legacy_exe_files_copies_once(tmp_path):
    legacy_dir = tmp_path / "exe_folder"
    target_dir = tmp_path / "appdata" / "LabDefense"
    legacy_dir.mkdir(parents=True)
    target_dir.mkdir(parents=True)

    (legacy_dir / "config.json").write_text('{"gemini_model": "gemini-3.8-flash"}', encoding="utf-8")
    (legacy_dir / "model_stats.json").write_text('{"m": {"ewma": 1.0}}', encoding="utf-8")
    # Pre-existing file in target_dir must NOT be overwritten
    (target_dir / "model_stats.json").write_text('{"existing": true}', encoding="utf-8")

    cfg_mod._migrate_legacy_exe_files(target_dir, exe_dir=legacy_dir)
    assert (target_dir / "config.json").read_text(encoding="utf-8") == '{"gemini_model": "gemini-3.8-flash"}'
    assert (target_dir / "model_stats.json").read_text(encoding="utf-8") == '{"existing": true}'


def test_load_config_preserves_custom_vad_wait_and_always_on_top(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    env_file = tmp_path / ".env"
    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(cfg_mod, "ENV_FILE", env_file)
    monkeypatch.setattr(cfg_mod, "get_stored_api_key", lambda: "")

    cfg_file.write_text(
        json.dumps(
            {
                "vad_silence_duration": 2.0,
                "vad_wait_mode": "long",
                "vad_max_speech_duration": 60.0,
                "always_on_top": False,
            }
        ),
        encoding="utf-8",
    )

    loaded = cfg_mod.load_config()
    assert loaded["vad_silence_duration"] == 2.0
    assert loaded["vad_wait_mode"] == "long"
    assert loaded["vad_max_speech_duration"] == 60.0
    assert loaded["always_on_top"] is False
    assert loaded["auto_start_listening"] is False
    assert loaded["check_updates_on_startup"] is True

    cfg_file.write_text(json.dumps({"auto_start_listening": True}), encoding="utf-8")
    loaded2 = cfg_mod.load_config()
    assert loaded2["auto_start_listening"] is True


