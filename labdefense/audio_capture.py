import io
import wave
import time
import threading
from collections import deque
from concurrent.futures import Future, TimeoutError
from queue import Empty, SimpleQueue
import numpy as np
from typing import Any, Callable, Optional, List, Tuple

from labdefense.process_audio import ProcessAudioStream

try:
    import pyaudiowpatch as pyaudio
    PYAUDIO_AVAILABLE = True
except ImportError as e:
    pyaudio = None
    PYAUDIO_AVAILABLE = False

try:
    import sounddevice as sd
    SOUNDDEVICE_AVAILABLE = True
except ImportError:
    sd = None
    SOUNDDEVICE_AVAILABLE = False

if not PYAUDIO_AVAILABLE and not SOUNDDEVICE_AVAILABLE:
    print("[AudioCapture] Neither pyaudiowpatch nor sounddevice is available. Audio capture disabled.")


_LOOPBACK_HINTS = ("blackhole", "loopback", "soundflower", "vb-cable")


def _is_virtual_loopback_name(name: str) -> bool:
    low = (name or "").lower()
    return any(tok in low for tok in _LOOPBACK_HINTS)


def _sd_input_devices(devices_list: Optional[Any] = None) -> dict[str, dict]:
    """Lists physical input microphones via sounddevice, excluding virtual loopback drivers."""
    if devices_list is None:
        if not SOUNDDEVICE_AVAILABLE or sd is None:
            return {}
        devices_list = sd.query_devices()
    devices: dict[str, dict] = {}
    for idx, dev in enumerate(devices_list):
        max_ch = int(dev.get("max_input_channels", 0) or 0)
        name = str(dev.get("name", f"Device {idx}"))
        if max_ch <= 0 or _is_virtual_loopback_name(name):
            continue
        key = name
        ordinal = 2
        while key in devices:
            key = f"{name} #{ordinal}"
            ordinal += 1
        devices[key] = {
            "index": int(dev.get("index", idx)),
            "name": name,
            "defaultSampleRate": float(dev.get("default_samplerate", 48000) or 48000),
            "maxInputChannels": max_ch,
        }
    return devices


def _sd_loopback_device(devices_list: Optional[Any] = None) -> Optional[dict]:
    """Finds the first installed virtual loopback input device (e.g. BlackHole 2ch) on macOS."""
    if devices_list is None:
        if not SOUNDDEVICE_AVAILABLE or sd is None:
            return None
        devices_list = sd.query_devices()
    for idx, dev in enumerate(devices_list):
        max_ch = int(dev.get("max_input_channels", 0) or 0)
        name = str(dev.get("name", ""))
        if max_ch > 0 and _is_virtual_loopback_name(name):
            return {
                "index": int(dev.get("index", idx)),
                "name": name,
                "defaultSampleRate": float(dev.get("default_samplerate", 48000) or 48000),
                "maxInputChannels": max_ch,
            }
    return None


class _SoundDeviceStreamAdapter:
    """Adapter around sounddevice.InputStream exposing PyAudio-like non-blocking read methods."""

    def __init__(self, device_index: Optional[int], rate: int, channels: int):
        self._channels = max(1, int(channels))
        self._lock = threading.Lock()
        self._chunks: deque[bytes] = deque(maxlen=64)
        self._avail_frames = 0
        self._stream = sd.InputStream(
            device=device_index,
            samplerate=int(rate),
            channels=self._channels,
            dtype="int16",
            blocksize=1024,
            callback=self._callback,
        )
        self._stream.start()

    def _callback(self, indata, frames, _time_info, _status):
        raw = bytes(indata)
        with self._lock:
            if len(self._chunks) == self._chunks.maxlen:
                dropped = self._chunks.popleft()
                self._avail_frames = max(0, self._avail_frames - len(dropped) // (2 * self._channels))
            self._chunks.append(raw)
            self._avail_frames += int(frames)

    def get_read_available(self) -> int:
        with self._lock:
            return self._avail_frames

    def read(self, _num_frames: int, exception_on_overflow: bool = False) -> bytes:
        with self._lock:
            if not self._chunks:
                return b""
            data = b"".join(self._chunks)
            self._chunks.clear()
            self._avail_frames = 0
            return data

    def close(self):
        try:
            self._stream.stop()
        except Exception:
            pass
        try:
            self._stream.close()
        except Exception:
            pass


def _microphone_devices(p: Any) -> dict[str, dict]:
    devices = {}
    for device in p.get_device_info_generator_by_host_api(host_api_type=pyaudio.paWASAPI):
        if device["maxInputChannels"] <= 0 or device.get("isLoopbackDevice"):
            continue
        host = p.get_host_api_info_by_index(device["hostApi"])["name"]
        label = f"{device['name']} ({host})"
        key = label
        ordinal = 2
        while key in devices:
            key = f"{label} #{ordinal}"
            ordinal += 1
        devices[key] = device
    return devices


def compute_adaptive_silence_duration(
    base_duration: float,
    speech_elapsed: float,
    wait_mode: str = "fast",
) -> float:
    """Extends silence threshold for longer utterances so mid-sentence pauses don't clip questions."""
    if wait_mode == "manual":
        return float("inf")
    if wait_mode == "long":
        effective_base = max(1.8, base_duration)
        if speech_elapsed <= 3.0:
            return effective_base
        extra = 0.25 * ((speech_elapsed - 3.0) / 4.0)
        cap = min(5.0, max(effective_base + 0.6, 2.5))
        return max(effective_base, min(cap, effective_base + extra))
    if speech_elapsed <= 3.0:
        return base_duration
    extra = 0.15 * ((speech_elapsed - 3.0) / 4.0)
    cap = min(5.0, max(1.0, base_duration + 0.45))
    return max(base_duration, min(cap, base_duration + extra))


def select_active_chunk(
    audio_source: str,
    readings: dict[str, tuple[np.ndarray, float]],
    has_loopback: bool,
    fallback_chunk: np.ndarray,
) -> tuple[np.ndarray, float, str]:
    """Selects audio stream chunk and source tag; in 'both' mode picks the louder of loopback and mic."""
    lb_chunk, lb_rms = readings.get("loopback", (fallback_chunk, 0.0))
    mic_chunk, mic_rms = readings.get("mic", (fallback_chunk, 0.0))

    if audio_source == "loopback":
        return (lb_chunk, lb_rms, "loopback") if len(lb_chunk) > 0 else (fallback_chunk, 0.0, "loopback")
    if audio_source == "mic":
        return (mic_chunk, mic_rms, "mic") if len(mic_chunk) > 0 else (fallback_chunk, 0.0, "mic")

    has_lb_samples = len(lb_chunk) > 0
    has_mic_samples = len(mic_chunk) > 0
    if has_lb_samples and has_mic_samples:
        if lb_rms >= mic_rms:
            return lb_chunk, lb_rms, "loopback"
        return mic_chunk, mic_rms, "mic"
    if has_lb_samples:
        return lb_chunk, lb_rms, "loopback"
    if has_mic_samples:
        return mic_chunk, mic_rms, "mic"
    return fallback_chunk, 0.0, "both"


class AudioCapture:
    def __init__(
        self,
        silence_threshold: float = 90.0,
        silence_duration: float = 0.75,
        min_speech_duration: float = 0.35,
        max_speech_duration: float = 28.0,
        target_sample_rate: int = 16000,
        audio_source: str = "both",  # "both", "loopback", "mic"
        wait_mode: str = "fast",     # "fast", "long", "manual"
        on_speech_detected: Optional[Callable[[], None]] = None,
        on_speech_cancelled: Optional[Callable[[], None]] = None,
        on_question_ready: Optional[Callable[[bytes], None]] = None,
        on_level_update: Optional[Callable[[float], None]] = None,
        on_pcm_chunk: Optional[Callable[[bytes, float, bool], None]] = None,
        on_utterance_pause: Optional[Callable[[], None]] = None,
        on_target_app_lost: Optional[Callable[[str], None]] = None,
        microphone_device: Optional[str] = None,
    ):
        self.silence_threshold = silence_threshold
        self.silence_duration = silence_duration
        self.min_speech_duration = min_speech_duration
        self.max_speech_duration = max_speech_duration
        self.target_sample_rate = target_sample_rate
        self.audio_source = audio_source
        self.microphone_device = microphone_device
        self._microphone_refresh_requests: SimpleQueue[Future[Optional[list[str]]]] = SimpleQueue()
        self.wait_mode = wait_mode if wait_mode in ("fast", "long", "manual") else "fast"

        self.on_speech_detected = on_speech_detected
        self.on_speech_cancelled = on_speech_cancelled
        self.on_question_ready = on_question_ready
        self.on_level_update = on_level_update
        self.on_pcm_chunk = on_pcm_chunk
        self.on_utterance_pause = on_utterance_pause
        self.on_target_app_lost = on_target_app_lost

        self.is_running = False
        self.is_paused = False
        self._force_flush = False
        self._live_streaming = False
        self.last_segment_source = ""
        self._thread: Optional[threading.Thread] = None

        self._dictation_lock = threading.Lock()
        self._dictating = False
        self._dictation_frames: list[np.ndarray] = []
        self._dictation_max_samples = int(target_sample_rate * 60)
        self._dictation_sample_count = 0

        self._target_lock = threading.Lock()
        self._target_pid: Optional[int] = None
        self._target_app_name: str = ""

    def set_audio_source(self, source: str):
        """Switch between 'both', 'loopback', and 'mic' dynamically."""
        self.audio_source = source

    def set_microphone_device(self, device: Optional[str]):
        self.microphone_device = device

    def list_microphones(self) -> Optional[list[str]]:
        if not PYAUDIO_AVAILABLE and not SOUNDDEVICE_AVAILABLE:
            return []
        if self.is_running:
            result: Future[Optional[list[str]]] = Future()
            self._microphone_refresh_requests.put(result)
            try:
                return result.result(timeout=1.5)
            except TimeoutError:
                return None
        if not PYAUDIO_AVAILABLE and SOUNDDEVICE_AVAILABLE:
            try:
                return list(_sd_input_devices())
            except Exception as e:
                print(f"[AudioCapture] Could not list sounddevice microphones: {e}")
                return None
        try:
            with pyaudio.PyAudio() as p:
                return list(_microphone_devices(p))
        except Exception as e:
            print(f"[AudioCapture] Could not list microphones: {e}")
            return None

    def set_target_process(self, pid: Optional[int], app_name: str = ""):
        """Sets a target application PID for per-process loopback capture (None = all system audio)."""
        with self._target_lock:
            self._target_pid = int(pid) if pid else None
            self._target_app_name = app_name or ""

    def set_wait_mode(self, mode: str):
        """Switch question wait mode between 'fast', 'long', and 'manual'."""
        if mode in ("fast", "long", "manual"):
            self.wait_mode = mode

    def start_dictation(self) -> bool:
        """Starts microphone recording for speech-to-text dictation into the input field."""
        with self._dictation_lock:
            self._dictating = True
            self._dictation_frames = []
            self._dictation_sample_count = 0
        return True

    def stop_dictation(self) -> Optional[bytes]:
        """Stops dictation and returns recorded WAV bytes if >= 0.2s, otherwise None."""
        with self._dictation_lock:
            self._dictating = False
            frames = self._dictation_frames
            self._dictation_frames = []
            self._dictation_sample_count = 0
        if not frames:
            return None
        full = np.concatenate(frames)
        if len(full) < int(self.target_sample_rate * 0.2):
            return None
        return self._encode_to_wav(full)

    def set_live_streaming(self, enabled: bool):
        """Toggles continuous PCM chunk streaming + Hybrid VAD pause callbacks."""
        self._live_streaming = bool(enabled)

    def start(self, paused: bool = False):
        if not PYAUDIO_AVAILABLE and not SOUNDDEVICE_AVAILABLE:
            print("[AudioCapture] Audio capture skipped because no audio backend is available.")
            self.is_running = False
            self.is_paused = bool(paused)
            return
        if self.is_running:
            return
        self.is_running = True
        self.is_paused = bool(paused)
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

    def pause(self):
        self.is_paused = True

    def resume(self):
        self.is_paused = False

    def force_flush(self):
        """Immediately finishes current speech buffer and sends it to AI."""
        self._force_flush = True

    def stop(self):
        self.is_running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _open_streams(self, p: Any, microphone_device: Optional[str]) -> List[Tuple[str, object, int, int]]:
        """Opens both Loopback (system audio) and Microphone streams safely."""
        streams = []

        # 1. Open Default WASAPI Loopback (Speakers/Headphones)
        try:
            lb_dev = p.get_default_wasapi_loopback()
            lb_rate = int(lb_dev["defaultSampleRate"])
            lb_ch = int(lb_dev["maxInputChannels"])
            lb_stream = p.open(
                format=pyaudio.paInt16,
                channels=lb_ch,
                rate=lb_rate,
                input=True,
                input_device_index=lb_dev["index"],
                frames_per_buffer=1024,
            )
            streams.append(("loopback", lb_stream, lb_rate, lb_ch))
            print(f"[AudioCapture] Loopback ready: {lb_dev['name']} ({lb_rate} Hz, {lb_ch} ch)")
        except Exception as e:
            print(f"[AudioCapture] Could not open WASAPI loopback: {e}")

        for selection in (microphone_device, None) if microphone_device else (None,):
            try:
                mic_dev = _microphone_devices(p)[selection] if selection else p.get_default_input_device_info()
                mic_rate = int(mic_dev["defaultSampleRate"])
                mic_ch = max(1, min(2, int(mic_dev["maxInputChannels"])))
                mic_stream = p.open(
                    format=pyaudio.paInt16,
                    channels=mic_ch,
                    rate=mic_rate,
                    input=True,
                    input_device_index=mic_dev["index"],
                    frames_per_buffer=1024,
                )
                streams.append(("mic", mic_stream, mic_rate, mic_ch))
                print(f"[AudioCapture] Microphone ready: {mic_dev['name']} ({mic_rate} Hz, {mic_ch} ch)")
                break
            except Exception as e:
                print(f"[AudioCapture] Could not open microphone {selection or 'default'}: {e}")

        return streams

    def _open_sounddevice_streams(self, microphone_device: Optional[str]) -> List[Tuple[str, object, int, int]]:
        """Opens virtual loopback (e.g. BlackHole 2ch) and microphone streams via sounddevice on macOS."""
        streams: List[Tuple[str, object, int, int]] = []
        if not SOUNDDEVICE_AVAILABLE or sd is None:
            return streams

        try:
            lb_dev = _sd_loopback_device()
            if lb_dev is not None:
                lb_rate = int(lb_dev["defaultSampleRate"])
                lb_ch = max(1, min(2, int(lb_dev["maxInputChannels"])))
                lb_stream = _SoundDeviceStreamAdapter(lb_dev["index"], lb_rate, lb_ch)
                streams.append(("loopback", lb_stream, lb_rate, lb_ch))
                print(f"[AudioCapture] Virtual loopback ready: {lb_dev['name']} ({lb_rate} Hz, {lb_ch} ch)")
        except Exception as e:
            print(f"[AudioCapture] Could not open virtual loopback: {e}")

        sd_mics = _sd_input_devices()
        for selection in (microphone_device, None) if microphone_device else (None,):
            try:
                if selection and selection in sd_mics:
                    mic_dev = sd_mics[selection]
                    mic_idx = mic_dev["index"]
                    mic_name = mic_dev["name"]
                    mic_rate = int(mic_dev["defaultSampleRate"])
                    mic_ch = max(1, min(2, int(mic_dev["maxInputChannels"])))
                else:
                    default_in = sd.query_devices(kind="input")
                    mic_idx = None
                    mic_name = str(default_in.get("name", "Default Microphone"))
                    mic_rate = int(default_in.get("default_samplerate", 48000) or 48000)
                    mic_ch = max(1, min(2, int(default_in.get("max_input_channels", 1) or 1)))
                mic_stream = _SoundDeviceStreamAdapter(mic_idx, mic_rate, mic_ch)
                streams.append(("mic", mic_stream, mic_rate, mic_ch))
                print(f"[AudioCapture] Microphone ready: {mic_name} ({mic_rate} Hz, {mic_ch} ch)")
                break
            except Exception as e:
                print(f"[AudioCapture] Could not open sounddevice microphone {selection or 'default'}: {e}")

        return streams

    @staticmethod
    def _close_streams(p, streams):
        for _, stream, _, _ in streams:
            try:
                stream.close()
            except Exception:
                pass
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass

    def _read_stream_16k(self, stream, orig_rate: int, channels: int) -> Tuple[np.ndarray, float]:
        """Reads all currently available frames from a stream without blocking and resamples to 16kHz mono."""
        try:
            avail = stream.get_read_available()
            if avail <= 0:
                return np.zeros(0, dtype=np.int16), 0.0
            # Cap single read to 0.25s to avoid huge bursts
            to_read = min(avail, orig_rate // 4)
            raw_data = stream.read(to_read, exception_on_overflow=False)
            audio_data = np.frombuffer(raw_data, dtype=np.int16)
            if len(audio_data) == 0:
                return np.zeros(0, dtype=np.int16), 0.0

            if channels > 1:
                # Truncate to exact multiple of channels
                valid_len = (len(audio_data) // channels) * channels
                audio_data = audio_data[:valid_len].reshape(-1, channels).mean(axis=1).astype(np.int16)

            rms = float(np.sqrt(np.mean(audio_data.astype(float) ** 2)))

            # Resample to target_sample_rate (16000 Hz)
            if orig_rate != self.target_sample_rate and len(audio_data) > 1:
                num_samples = max(1, int(len(audio_data) * float(self.target_sample_rate) / orig_rate))
                audio_16k = np.interp(
                    np.linspace(0, len(audio_data), num_samples, endpoint=False),
                    np.arange(len(audio_data)),
                    audio_data
                ).astype(np.int16)
            else:
                audio_16k = audio_data

            return audio_16k, rms
        except Exception:
            return np.zeros(0, dtype=np.int16), 0.0

    def _capture_loop(self):
        if (not PYAUDIO_AVAILABLE or pyaudio is None) and not SOUNDDEVICE_AVAILABLE:
            self.is_running = False
            return
        p = None
        streams = []
        applied_microphone = None
        initialize_audio = True

        # Pre-roll buffer (~0.51 seconds before speech starts so first word isn't clipped)
        preroll_frames = deque(maxlen=17)
        silent_30ms = np.zeros(int(self.target_sample_rate * 0.03), dtype=np.int16)
        has_loopback = False
        post_roll_keep_frames = 5  # ~0.15s trailing buffer

        speaking = False
        speech_frames = []
        silence_start_time = None
        silence_frame_count = 0
        speech_start_time = None
        active_source_tag = ""
        peak_rms = 0.0
        noise_floor = 35.0
        active_proc_stream: Optional[ProcessAudioStream] = None
        active_proc_pid: Optional[int] = None
        active_proc_name = ""

        while self.is_running:
            time.sleep(0.03)  # 30ms tick (~33 FPS)

            try:
                refresh = self._microphone_refresh_requests.get_nowait()
            except Empty:
                refresh = None

            desired_microphone = self.microphone_device
            microphone_changed = desired_microphone != applied_microphone
            if initialize_audio or refresh is not None or microphone_changed:
                initialize_audio = False
                applied_microphone = desired_microphone
                # PortAudio enumerates devices when its last instance is reopened.
                self._close_streams(p, streams)
                p = None
                streams = []
                devices = None
                if PYAUDIO_AVAILABLE and pyaudio is not None:
                    try:
                        p = pyaudio.PyAudio()
                        if refresh is not None:
                            devices = list(_microphone_devices(p))
                    except Exception as e:
                        print(f"[AudioCapture] Could not refresh audio devices: {e}")
                    if refresh is not None:
                        refresh.set_result(devices)
                    if p is not None:
                        streams = self._open_streams(p, applied_microphone)
                elif SOUNDDEVICE_AVAILABLE:
                    try:
                        if refresh is not None:
                            devices = list(_sd_input_devices())
                    except Exception as e:
                        print(f"[AudioCapture] Could not refresh sounddevice devices: {e}")
                    if refresh is not None:
                        refresh.set_result(devices)
                    streams = self._open_sounddevice_streams(applied_microphone)
                has_loopback = any(kind == "loopback" for kind, _, _, _ in streams)

            if microphone_changed:
                if speaking and self.on_speech_cancelled:
                    self.on_speech_cancelled()
                speaking = False
                speech_frames = []
                preroll_frames.clear()
                silence_start_time = None
                silence_frame_count = 0
                peak_rms = 0.0
                noise_floor = 35.0

            with self._target_lock:
                desired_pid = self._target_pid
                desired_name = self._target_app_name

            if desired_pid != active_proc_pid:
                if active_proc_stream is not None:
                    active_proc_stream.stop()
                    active_proc_stream = None
                active_proc_pid = desired_pid
                active_proc_name = desired_name
                if desired_pid is not None:
                    proc_stream = ProcessAudioStream(desired_pid, self.target_sample_rate)
                    if proc_stream.start():
                        active_proc_stream = proc_stream
                    else:
                        active_proc_pid = None
                        with self._target_lock:
                            if self._target_pid == desired_pid:
                                self._target_pid = None
                                self._target_app_name = ""
                        if self.on_target_app_lost:
                            self.on_target_app_lost(desired_name or str(desired_pid))

            if active_proc_stream is not None and not active_proc_stream.is_alive():
                lost_name = active_proc_name or str(active_proc_pid)
                active_proc_stream.stop()
                active_proc_stream = None
                active_proc_pid = None
                active_proc_name = ""
                with self._target_lock:
                    self._target_pid = None
                    self._target_app_name = ""
                if self.on_target_app_lost:
                    self.on_target_app_lost(lost_name)

            if self._dictating:
                readings: dict[str, tuple[np.ndarray, float]] = {}
                for kind, st, rate, ch in streams:
                    readings[kind] = self._read_stream_16k(st, rate, ch)
                mic_chunk, mic_rms = readings.get("mic", (silent_30ms, 0.0))
                if len(mic_chunk) == 0:
                    mic_chunk, mic_rms, _ = select_active_chunk(
                        self.audio_source, readings, has_loopback, silent_30ms
                    )
                if speaking:
                    speaking = False
                    speech_frames = []
                    silence_start_time = None
                    silence_frame_count = 0
                    speech_start_time = None
                    peak_rms = 0.0
                with self._dictation_lock:
                    if (
                        self._dictating
                        and len(mic_chunk) > 0
                        and self._dictation_sample_count < self._dictation_max_samples
                    ):
                        self._dictation_frames.append(mic_chunk)
                        self._dictation_sample_count += len(mic_chunk)
                if self._live_streaming and self.on_pcm_chunk and len(mic_chunk) > 0:
                    self.on_pcm_chunk(mic_chunk.tobytes(), mic_rms, True)
                if self.on_level_update:
                    self.on_level_update(mic_rms)
                continue

            if self.is_paused:
                # Drain streams while paused so old audio doesn't pile up
                for _, st, r, c in streams:
                    self._read_stream_16k(st, r, c)
                if active_proc_stream is not None:
                    active_proc_stream.read_16k()
                if speaking:
                    speaking = False
                    speech_frames = []
                    silence_start_time = None
                    silence_frame_count = 0
                    speech_start_time = None
                if self.on_level_update:
                    self.on_level_update(0.0)
                continue

            readings: dict[str, tuple[np.ndarray, float]] = {}
            for kind, st, rate, ch in streams:
                readings[kind] = self._read_stream_16k(st, rate, ch)
            if active_proc_stream is not None:
                readings["loopback"] = active_proc_stream.read_16k()

            best_chunk, best_rms, chunk_source = select_active_chunk(
                self.audio_source,
                readings,
                has_loopback or (active_proc_stream is not None),
                silent_30ms,
            )

            if self.on_level_update:
                self.on_level_update(best_rms)

            if self._live_streaming and self.on_pcm_chunk and len(best_chunk) > 0:
                self.on_pcm_chunk(best_chunk.tobytes(), best_rms, speaking)

            now = time.time()

            # Check if user pressed "Force Answer"
            if self._force_flush:
                self._force_flush = False
                if self._live_streaming:
                    if self.on_utterance_pause:
                        self.on_utterance_pause()
                    speaking = False
                    speech_frames = []
                    silence_start_time = None
                    silence_frame_count = 0
                    speech_start_time = None
                    peak_rms = 0.0
                    continue
                if speech_frames:
                    self.last_segment_source = active_source_tag or chunk_source
                    full_signal = np.concatenate(speech_frames)
                    wav_bytes = self._encode_to_wav(full_signal)
                    if self.on_question_ready:
                        self.on_question_ready(wav_bytes)
                    speaking = False
                    speech_frames = []
                    silence_start_time = None
                    silence_frame_count = 0
                    speech_start_time = None
                    peak_rms = 0.0
                    continue

            # Adaptive thresholds:
            # Start speech when RMS exceeds user threshold AND is clearly above background noise floor
            start_threshold = max(self.silence_threshold, noise_floor * 1.8)
            # Stop speech when RMS drops below user threshold OR drops below 25% of speaker's peak volume
            stop_threshold = max(self.silence_threshold * 0.85, noise_floor * 1.35, min(peak_rms * 0.22, 350.0))

            if not speaking:
                if best_rms > start_threshold:
                    speaking = True
                    speech_start_time = now
                    silence_start_time = None
                    silence_frame_count = 0
                    active_source_tag = chunk_source
                    peak_rms = best_rms
                    speech_frames = list(preroll_frames)
                    speech_frames.append(best_chunk)
                    if self.on_speech_detected:
                        self.on_speech_detected()
                else:
                    # Update background noise floor smoothly during silence
                    if best_rms > 0.1:
                        noise_floor = 0.95 * noise_floor + 0.05 * min(best_rms, 250.0)
                    preroll_frames.append(best_chunk)
            else:
                # Currently speaking
                speech_frames.append(best_chunk)
                if best_rms > peak_rms:
                    peak_rms = best_rms

                if best_rms > stop_threshold:
                    silence_start_time = None
                    silence_frame_count = 0
                else:
                    silence_frame_count += 1
                    if silence_start_time is None:
                        silence_start_time = now
                    else:
                        adaptive_silence = compute_adaptive_silence_duration(
                            self.silence_duration,
                            now - speech_start_time,
                            wait_mode=self.wait_mode,
                        )
                        if now - silence_start_time >= adaptive_silence:
                            if self._live_streaming:
                                if self.on_utterance_pause:
                                    self.on_utterance_pause()
                                speaking = False
                                speech_frames = []
                                silence_start_time = None
                                silence_frame_count = 0
                                speech_start_time = None
                                peak_rms = 0.0
                                continue
                            # End of utterance detected; keep up to ~0.15s post-roll
                            speech_only_duration = (now - speech_start_time) - adaptive_silence
                            if speech_only_duration >= self.min_speech_duration:
                                trim = max(0, silence_frame_count - post_roll_keep_frames)
                                frames_to_send = speech_frames[:-trim] if trim > 0 else speech_frames
                                if frames_to_send:
                                    self.last_segment_source = active_source_tag or chunk_source
                                    full_signal = np.concatenate(frames_to_send)
                                    wav_bytes = self._encode_to_wav(full_signal)
                                    if self.on_question_ready:
                                        self.on_question_ready(wav_bytes)
                            else:
                                if self.on_speech_cancelled:
                                    self.on_speech_cancelled()

                            speaking = False
                            speech_frames = []
                            silence_start_time = None
                            silence_frame_count = 0
                            speech_start_time = None
                            peak_rms = 0.0
                            continue

                # Cap maximum continuous speech so it doesn't grow forever
                if now - speech_start_time >= self.max_speech_duration:
                    if self._live_streaming:
                        if self.on_utterance_pause:
                            self.on_utterance_pause()
                        speaking = False
                        speech_frames = []
                        silence_start_time = None
                        silence_frame_count = 0
                        speech_start_time = None
                        peak_rms = 0.0
                        continue
                    self.last_segment_source = active_source_tag or chunk_source
                    full_signal = np.concatenate(speech_frames)
                    wav_bytes = self._encode_to_wav(full_signal)
                    if self.on_question_ready:
                        self.on_question_ready(wav_bytes)
                    speaking = False
                    speech_frames = []
                    silence_start_time = None
                    silence_frame_count = 0
                    speech_start_time = None
                    peak_rms = 0.0

        if active_proc_stream is not None:
            active_proc_stream.stop()
        self._close_streams(p, streams)
        print("[AudioCapture] Stopped successfully.")

    def _encode_to_wav(self, audio_16k_mono: np.ndarray) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)  # 16-bit
            wf.setframerate(self.target_sample_rate)
            wf.writeframes(audio_16k_mono.tobytes())

        buf.seek(0)
        return buf.read()
