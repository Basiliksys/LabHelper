import os
import sys
import json
import shutil
from pathlib import Path
from typing import Optional

try:
    from dotenv import load_dotenv, set_key as dotenv_set_key
except ImportError:
    load_dotenv = None
    dotenv_set_key = None

try:
    import keyring
    KEYRING_AVAILABLE = True
except ImportError:
    keyring = None
    KEYRING_AVAILABLE = False


def _get_base_dir() -> Path:
    """Returns OS-appropriate config directory when frozen, or repository root when running from source."""
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "LabDefense"
        if sys.platform == "win32":
            appdata = os.environ.get("APPDATA")
            if appdata:
                return Path(appdata) / "LabDefense"
            return Path.home() / "AppData" / "Roaming" / "LabDefense"
        return Path.home() / ".config" / "LabDefense"
    return Path(__file__).resolve().parent.parent


def _migrate_legacy_exe_files(target_dir: Path, exe_dir: Optional[Path] = None):
    """One-time copy of config.json / model_stats.json / .env from legacy exe folder to %APPDATA%\\LabDefense."""
    src_dir = exe_dir if exe_dir is not None else Path(sys.executable).resolve().parent
    if src_dir.resolve() == target_dir.resolve():
        return
    for fname in ("config.json", "model_stats.json", ".env"):
        src = src_dir / fname
        dst = target_dir / fname
        if src.exists() and not dst.exists():
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            except Exception as e:
                print(f"[Config] Migration warning for {fname}: {e}")


BASE_DIR = _get_base_dir()
if getattr(sys, "frozen", False) and sys.platform == "win32":
    _migrate_legacy_exe_files(BASE_DIR)

CONFIG_FILE = BASE_DIR / "config.json"
ENV_FILE = BASE_DIR / ".env"

if load_dotenv is not None:
    load_dotenv(ENV_FILE)

KEYRING_SERVICE = "LabDefenseCopilot"
KEYRING_USERNAME = "gemini_api_key"
APP_VERSION = "1.1.6"
GITHUB_REPO = "Basiliksys/LabHelper"

SUPPORTED_MODELS = {
    "gemini-3.5-flash-lite": "Gemini 3.5 Flash-Lite (найшвидша, мінімальна затримка)",
    "gemini-3.6-flash": "Gemini 3.6 Flash (швидка, збалансована)",
    "gemini-3.5-flash": "Gemini 3.5 Flash (швидка, стабільний резерв)",
    "gemini-3.8-flash": "Gemini 3.8 Flash (просунута Flash)",
    "gemini-4-hydrogen": "Gemini 4 Hydrogen (швидка мультимодальна Gemini 4)",
    "gemini-3.1-flash-lite": "Gemini 3.1 Flash-Lite (швидкий резерв)",
}

LIVE_MODELS = {
    "gemini-3.5-transcribe-live": "Gemini 3.5 Transcribe Live (гібрид: жива транскрипція + відповідь основною моделлю)",
    "gemini-3.8-live": "Gemini 3.8 Live (прямий Live-діалог, найкраще для Дубляжу без файлів)",
    "gemini-3.8-live-extended-thinking": "Gemini 3.8 Live Extended Thinking (прямий Live з міркуванням)",
}

DEPRECATED_MODEL_MAP = {
    "gemini-1.5-flash": "gemini-4-hydrogen",
    "gemini-1.5-pro": "gemini-4-hydrogen",
    "gemini-2.0-flash": "gemini-4-hydrogen",
    "gemini-2.0-flash-lite": "gemini-3.5-flash-lite",
    "gemini-2.5-flash": "gemini-4-hydrogen",
    "gemini-2.5-flash-lite": "gemini-3.5-flash-lite",
    "gemini-2.5-pro": "gemini-4-hydrogen",
    "gemini-4-argon": "gemini-4-hydrogen",
    "gemini-4-carbon": "gemini-4-hydrogen",
}


def normalize_model_name(model_name: str | None) -> str:
    """Migrates empty or deprecated model IDs while preserving all current models."""
    cleaned = (model_name or "").strip()
    if not cleaned:
        return "gemini-3.5-flash-lite"
    return DEPRECATED_MODEL_MAP.get(cleaned, cleaned)


def get_stored_api_key() -> str:
    """Reads API key from Windows Credential Manager (keyring), falling back to environment/.env."""
    if KEYRING_AVAILABLE and keyring is not None:
        try:
            val = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
            if val and val.strip():
                return val.strip()
        except Exception as e:
            print(f"[Config] keyring read warning: {e}")

    env_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    return env_key.strip()


def set_stored_api_key(api_key: str) -> bool:
    """Saves API key securely into keyring (or .env fallback if keyring is unavailable)."""
    cleaned = (api_key or "").strip()
    if not cleaned:
        delete_stored_api_key()
        return True

    if KEYRING_AVAILABLE and keyring is not None:
        try:
            keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, cleaned)
            return True
        except Exception as e:
            print(f"[Config] keyring write warning: {e}")

    # Fallback: write to .env (never to config.json)
    try:
        ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
        os.environ["GEMINI_API_KEY"] = cleaned
        if dotenv_set_key is not None:
            if not ENV_FILE.exists():
                ENV_FILE.write_text("", encoding="utf-8")
            dotenv_set_key(str(ENV_FILE), "GEMINI_API_KEY", cleaned)
        else:
            ENV_FILE.write_text(f"GEMINI_API_KEY={cleaned}\n", encoding="utf-8")
        return True
    except Exception as e:
        print(f"[Config] Error writing .env fallback: {e}")
        return False


def delete_stored_api_key():
    if KEYRING_AVAILABLE and keyring is not None:
        try:
            keyring.delete_password(KEYRING_SERVICE, KEYRING_USERNAME)
        except Exception:
            pass


DEFAULT_CONFIG = {
    "gemini_api_key": "",
    "gemini_model": "gemini-3.5-flash-lite",
    "live_mode_enabled": False,
    "live_model": "gemini-3.5-transcribe-live",
    "assistant_mode": "defense",       # "defense" (суфлер по лабі), "dub" (чистий дубляж), "chat" (AI-чат)
    "audio_source": "both",            # "both" (PC + Mic), "loopback" (PC only), "mic" (Mic only)
    "stealth_mode": True,
    "always_on_top": True,
    "auto_start_listening": False,
    "show_hover_tooltips": True,
    "microphone_device": None,
    "check_updates_on_startup": True,
    "auto_rank_models": True,
    "two_tier_answers": True,
    "hud_opacity": 0.92,
    "hud_width": 540,
    "hud_height": 560,
    "hud_font_size": 13,
    "vad_silence_threshold": 90,       # RMS audio energy threshold
    "vad_silence_duration": 0.55,      # Seconds of silence to trigger end of speech (fast response)
    "vad_wait_mode": "fast",           # "fast", "long", "manual"
    "vad_max_speech_duration": 45.0,   # Max seconds for a single continuous question
    "sample_rate": 16000,              # Optimal for Gemini audio
    "hotkey_toggle_hud": "ctrl+shift+h",
    "hotkey_clear": "ctrl+shift+c",
    "hotkey_toggle_listen": "ctrl+shift+l",
    "hotkey_force_answer": "ctrl+shift+space",
    "hotkey_focus_input": "ctrl+shift+q",
    "hotkey_ask_clipboard": "ctrl+shift+v",
    "hotkey_ask_screen": "ctrl+shift+s",
    "hotkey_dictate": "ctrl+shift+d",
    "lab_directory": "",
    "report_file": "",
    "lab_profiles": [],
}


def upsert_lab_profile(
    profiles: list | None,
    lab_directory: str,
    report_file: str,
    name: str | None = None,
    max_profiles: int = 12,
) -> list[dict]:
    """Inserts or updates a saved lab profile by (lab_directory, report_file) or name."""
    lab_dir = (lab_directory or "").strip()
    rep = (report_file or "").strip()
    if not lab_dir and not rep:
        return list(profiles or [])

    clean_name = (name or "").strip()
    if not clean_name:
        clean_name = Path(lab_dir).name if lab_dir else Path(rep).stem

    updated: list[dict] = [
        {"name": clean_name, "lab_directory": lab_dir, "report_file": rep}
    ]
    for item in (profiles or []):
        if not isinstance(item, dict):
            continue
        p_dir = (item.get("lab_directory") or "").strip()
        p_rep = (item.get("report_file") or "").strip()
        p_name = (item.get("name") or "").strip()
        if (p_dir == lab_dir and p_rep == rep) or (name and p_name == clean_name):
            continue
        updated.append({"name": p_name or Path(p_dir).name, "lab_directory": p_dir, "report_file": p_rep})
        if len(updated) >= max_profiles:
            break
    return updated


def load_config() -> dict:
    config = DEFAULT_CONFIG.copy()
    legacy_key = ""
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
                if isinstance(saved, dict):
                    legacy_key = (saved.pop("gemini_api_key", "") or "").strip()
                    if "gemini_model" in saved:
                        saved["gemini_model"] = normalize_model_name(saved.get("gemini_model"))
                    if saved.get("vad_silence_threshold") == 600:
                        saved["vad_silence_threshold"] = 90
                    config.update(saved)
        except Exception as e:
            print(f"[Config] Error loading config.json: {e}")

    # One-time migration: move plaintext key out of config.json into secure storage
    if legacy_key:
        if set_stored_api_key(legacy_key):
            try:
                _write_config_file(config)
                print("[Config] Migrated API key from config.json to secure storage.")
            except Exception as e:
                print(f"[Config] Could not rewrite config.json during key migration: {e}")

    config["gemini_model"] = normalize_model_name(config.get("gemini_model"))
    config["live_mode_enabled"] = bool(config.get("live_mode_enabled", False))
    live_model = config.get("live_model")
    if not isinstance(live_model, str) or not live_model.strip():
        config["live_model"] = "gemini-3.5-transcribe-live"
    else:
        config["live_model"] = live_model.strip()
    if config.get("assistant_mode") not in ("defense", "dub", "chat"):
        config["assistant_mode"] = "defense"
    if config.get("vad_wait_mode") not in ("fast", "long", "manual"):
        config["vad_wait_mode"] = "fast"
    try:
        sil_dur = float(config.get("vad_silence_duration", 0.55))
    except (TypeError, ValueError):
        sil_dur = 0.55
    config["vad_silence_duration"] = max(0.3, min(5.0, sil_dur))
    try:
        max_speech = float(config.get("vad_max_speech_duration", 45.0))
    except (TypeError, ValueError):
        max_speech = 45.0
    config["vad_max_speech_duration"] = max(15.0, min(120.0, max_speech))
    config["always_on_top"] = bool(config.get("always_on_top", True))
    config["auto_start_listening"] = bool(config.get("auto_start_listening", False))
    config["show_hover_tooltips"] = bool(config.get("show_hover_tooltips", True))
    microphone_device = config.get("microphone_device")
    if isinstance(microphone_device, str):
        label, separator, ordinal = microphone_device.rpartition(" #")
        if not (separator and ordinal.isdecimal()):
            label = microphone_device
        if label.endswith(" (Windows WASAPI)"):
            config["microphone_device"] = microphone_device
        else:
            config["microphone_device"] = None
    else:
        config["microphone_device"] = None
    config["check_updates_on_startup"] = bool(config.get("check_updates_on_startup", True))
    try:
        font_size = int(config.get("hud_font_size", 13))
    except (TypeError, ValueError):
        font_size = 13
    config["hud_font_size"] = max(10, min(20, font_size))
    if not isinstance(config.get("lab_profiles"), list):
        config["lab_profiles"] = []

    stored_key = get_stored_api_key()
    config["gemini_api_key"] = stored_key or legacy_key
    return config


def _write_config_file(config: dict):
    """Writes config to config.json with gemini_api_key stripped."""
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    sanitized = {k: v for k, v in config.items() if k != "gemini_api_key"}
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(sanitized, f, indent=4, ensure_ascii=False)


def save_config(config: dict):
    try:
        if "gemini_api_key" in config:
            set_stored_api_key(config.get("gemini_api_key", ""))
        _write_config_file(config)
    except Exception as e:
        print(f"[Config] Error saving config.json: {e}")
