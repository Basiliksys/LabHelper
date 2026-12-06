import ctypes
import ctypes.wintypes
import os
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Optional

import numpy as np

try:
    import proctap
    PROCTAP_AVAILABLE = True
except Exception as e:
    proctap = None
    PROCTAP_AVAILABLE = False
    print(f"[ProcessAudio] proctap not available ({e}). Per-app audio disabled.")


_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_IGNORED_EXE_NAMES = {
    "applicationframehost.exe",
    "systemsettings.exe",
    "textinputhost.exe",
    "searchhost.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "lockapp.exe",
}


def is_process_alive(pid: int) -> bool:
    """Returns True if the given Windows PID is still running."""
    if not pid or pid <= 0:
        return False
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _get_process_exe_name(pid: int) -> str:
    """Returns executable filename (e.g. 'chrome.exe') for a Windows PID."""
    if sys.platform != "win32" or not pid:
        return ""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            buf_len = ctypes.wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
                return Path(buf.value).name
            return ""
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return ""


def _format_app_label(exe_name: str, title: str, max_len: int = 38) -> str:
    stem = Path(exe_name).stem if exe_name else "App"
    nice_name = stem[:1].upper() + stem[1:] if stem else "App"
    clean_title = (title or "").strip()
    if clean_title and clean_title.lower() != stem.lower():
        label = f"{nice_name} — {clean_title}"
    else:
        label = nice_name
    if len(label) > max_len:
        return label[: max_len - 1].rstrip() + "…"
    return label


def list_audio_apps(exclude_pid: Optional[int] = None) -> list[dict]:
    """Lists visible windowed applications on Windows for per-process audio capture."""
    if sys.platform != "win32":
        return []

    current_pid = int(exclude_pid if exclude_pid is not None else os.getpid())
    user32 = ctypes.windll.user32
    seen_exes: dict[str, dict] = {}

    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title_buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title_buf, length + 1)
        title = title_buf.value.strip()
        if not title:
            return True

        pid = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_pid = int(pid.value)
        if proc_pid <= 0 or proc_pid == current_pid:
            return True

        exe_name = _get_process_exe_name(proc_pid)
        if not exe_name:
            return True
        exe_key = exe_name.lower()
        if exe_key in _IGNORED_EXE_NAMES:
            return True

        if exe_key not in seen_exes:
            seen_exes[exe_key] = {
                "pid": proc_pid,
                "name": exe_name,
                "title": title,
                "label": _format_app_label(exe_name, title),
            }
        return True

    try:
        user32.EnumWindows(enum_proc(_callback), 0)
    except Exception as e:
        print(f"[ProcessAudio] EnumWindows error: {e}")
        return []

    apps = list(seen_exes.values())
    apps.sort(key=lambda item: item["label"].lower())
    return apps


def convert_proctap_pcm_to_mono_int16(
    pcm_bytes: bytes,
    src_rate: int = 48000,
    src_channels: int = 2,
    target_sample_rate: int = 16000,
) -> np.ndarray:
    """Converts proctap float32 PCM bytes into mono int16 samples at target_sample_rate."""
    if not pcm_bytes:
        return np.zeros(0, dtype=np.int16)
    samples = np.frombuffer(pcm_bytes, dtype=np.float32)
    if len(samples) == 0:
        return np.zeros(0, dtype=np.int16)

    if src_channels > 1:
        usable = (len(samples) // src_channels) * src_channels
        if usable == 0:
            return np.zeros(0, dtype=np.int16)
        mono = samples[:usable].reshape(-1, src_channels).mean(axis=1)
    else:
        mono = samples

    if src_rate != target_sample_rate and len(mono) > 0:
        if src_rate % target_sample_rate == 0:
            step = src_rate // target_sample_rate
            mono = mono[::step]
        else:
            new_len = max(1, int(len(mono) * target_sample_rate / src_rate))
            x_old = np.linspace(0.0, 1.0, len(mono), endpoint=False)
            x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
            mono = np.interp(x_new, x_old, mono)

    return np.clip(mono * 32767.0, -32768.0, 32767.0).astype(np.int16)


class ProcessAudioStream:
    """Non-blocking per-process audio stream backed by proctap.ProcessAudioCapture."""

    def __init__(self, pid: int, target_sample_rate: int = 16000):
        self.pid = int(pid)
        self.target_sample_rate = int(target_sample_rate)
        self._lock = threading.Lock()
        self._chunks: deque[np.ndarray] = deque()
        self._buffered_samples = 0
        self._max_buffer_samples = int(self.target_sample_rate * 2)
        self._tap = None
        self._running = False

    def _on_data(self, pcm_bytes: bytes, _frame_count: int):
        src_rate = getattr(proctap, "STANDARD_SAMPLE_RATE", 48000) if proctap else 48000
        src_channels = getattr(proctap, "STANDARD_CHANNELS", 2) if proctap else 2
        mono_16k = convert_proctap_pcm_to_mono_int16(
            pcm_bytes,
            src_rate=src_rate,
            src_channels=src_channels,
            target_sample_rate=self.target_sample_rate,
        )
        if len(mono_16k) == 0:
            return
        with self._lock:
            self._chunks.append(mono_16k)
            self._buffered_samples += len(mono_16k)
            while self._buffered_samples > self._max_buffer_samples and self._chunks:
                dropped = self._chunks.popleft()
                self._buffered_samples -= len(dropped)

    def start(self) -> bool:
        if not PROCTAP_AVAILABLE or proctap is None:
            return False
        if not is_process_alive(self.pid):
            return False
        try:
            self._tap = proctap.ProcessAudioCapture(pid=self.pid, on_data=self._on_data)
            self._tap.start()
            self._running = True
            return True
        except Exception as e:
            print(f"[ProcessAudio] Failed to start capture for PID {self.pid}: {e}")
            self._tap = None
            self._running = False
            return False

    def read_16k(self) -> tuple[np.ndarray, float]:
        with self._lock:
            if not self._chunks:
                return np.zeros(0, dtype=np.int16), 0.0
            chunks = list(self._chunks)
            self._chunks.clear()
            self._buffered_samples = 0
        audio = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
        if len(audio) == 0:
            return audio, 0.0
        rms = float(np.sqrt(np.mean(audio.astype(np.float32) ** 2)))
        return audio, rms

    def is_alive(self) -> bool:
        return self._running and is_process_alive(self.pid)

    def stop(self):
        self._running = False
        tap = self._tap
        self._tap = None
        if tap is not None:
            try:
                tap.stop()
            except Exception:
                pass
        with self._lock:
            self._chunks.clear()
            self._buffered_samples = 0
