import math
import numpy as np
from types import SimpleNamespace

import labdefense.audio_capture as audio_capture
from labdefense.audio_capture import AudioCapture, compute_adaptive_silence_duration, select_active_chunk
from labdefense.process_audio import ProcessAudioStream, convert_proctap_pcm_to_mono_int16, list_audio_apps


def test_adaptive_silence_duration():
    assert compute_adaptive_silence_duration(0.55, 1.0) == 0.55
    assert compute_adaptive_silence_duration(0.55, 3.0) == 0.55
    assert abs(compute_adaptive_silence_duration(0.55, 7.0) - 0.70) < 1e-6
    assert compute_adaptive_silence_duration(0.55, 30.0) == 1.0


def test_microphone_capture_resolves_current_index_and_falls_back(monkeypatch):
    default = {"name": "Default", "index": 1, "maxInputChannels": 1, "defaultSampleRate": 48000}
    usb = dict(default, name="USB", index=7, hostApi=0)
    loopback = dict(usb, name="Loopback", index=3, isLoopbackDevice=True)
    opened = []

    def open_stream(**kwargs):
        index = kwargs["input_device_index"]
        opened.append(index)
        return object()

    def wasapi_devices(*, host_api_type):
        assert host_api_type == 13
        return iter([usb, loopback])

    monkeypatch.setattr(audio_capture, "pyaudio", SimpleNamespace(paInt16=8, paWASAPI=13))
    backend = SimpleNamespace(
        get_default_wasapi_loopback=lambda: loopback,
        get_default_input_device_info=lambda: default,
        get_device_info_generator_by_host_api=wasapi_devices,
        get_host_api_info_by_index=lambda _: {"name": "WASAPI"},
        open=open_stream,
    )
    assert list(audio_capture._microphone_devices(backend)) == ["USB (WASAPI)"]
    capture = AudioCapture()
    capture._open_streams(backend, "USB (WASAPI)")
    capture._open_streams(backend, "Disconnected (WASAPI)")
    assert opened == [3, 7, 3, 1]


def test_select_active_chunk_both_uses_louder_of_loopback_and_mic():
    lb = np.ones(160, dtype=np.int16) * 50
    mic = np.ones(160, dtype=np.int16) * 900  # Loud user speech on mic
    fallback = np.zeros(160, dtype=np.int16)
    readings = {"loopback": (lb, 50.0), "mic": (mic, 900.0)}

    # In 'both' mode, louder mic is selected over quiet loopback
    chunk, rms, tag = select_active_chunk("both", readings, has_loopback=True, fallback_chunk=fallback)
    assert tag == "mic"
    assert rms == 900.0
    assert np.array_equal(chunk, mic)

    # When loopback is louder than mic, 'both' selects loopback
    lb_loud = np.ones(160, dtype=np.int16) * 1200
    chunk_lb, rms_lb, tag_lb = select_active_chunk(
        "both", {"loopback": (lb_loud, 1200.0), "mic": (mic, 900.0)}, has_loopback=True, fallback_chunk=fallback
    )
    assert tag_lb == "loopback"
    assert rms_lb == 1200.0
    assert np.array_equal(chunk_lb, lb_loud)

    # Explicit 'loopback' ignores mic even if mic is louder
    chunk2, rms2, tag2 = select_active_chunk("loopback", readings, has_loopback=True, fallback_chunk=fallback)
    assert tag2 == "loopback"
    assert rms2 == 50.0

    # Explicit 'mic' mode uses mic even if loopback exists
    chunk3, rms3, tag3 = select_active_chunk("mic", readings, has_loopback=True, fallback_chunk=fallback)
    assert tag3 == "mic"
    assert rms3 == 900.0


def test_wait_modes_silence_duration_and_dictation_buffer():
    # 'long' mode tolerates pauses >= 1.8s and scales up
    assert compute_adaptive_silence_duration(0.55, 1.0, wait_mode="long") >= 1.8
    assert compute_adaptive_silence_duration(2.2, 1.0, wait_mode="long") == 2.2
    assert compute_adaptive_silence_duration(0.55, 20.0, wait_mode="long") >= 2.4

    # 'manual' mode never auto-splits on silence
    assert math.isinf(compute_adaptive_silence_duration(0.55, 1.0, wait_mode="manual"))
    assert math.isinf(compute_adaptive_silence_duration(2.5, 40.0, wait_mode="manual"))

    cap = AudioCapture(target_sample_rate=16000)
    cap.set_wait_mode("long")
    assert cap.wait_mode == "long"

    assert cap.start_dictation() is True
    assert cap.stop_dictation() is None

    cap.start_dictation()
    cap._dictation_frames.append(np.ones(4000, dtype=np.int16) * 500)  # 0.25s
    wav = cap.stop_dictation()
    assert wav is not None and wav[:4] == b"RIFF"


def test_start_paused_target_process_and_proctap_conversion():
    cap = AudioCapture(target_sample_rate=16000)
    cap.start(paused=True)
    assert cap.is_paused is True

    cap.set_target_process(12345, "Zoom")
    assert cap._target_pid == 12345
    assert cap._target_app_name == "Zoom"
    cap.set_target_process(None)
    assert cap._target_pid is None

    # 48kHz stereo float32 -> 16kHz mono int16 (factor 3 downsample)
    stereo_48k = np.full((480, 2), 0.5, dtype=np.float32)
    mono_16k = convert_proctap_pcm_to_mono_int16(
        stereo_48k.tobytes(), src_rate=48000, src_channels=2, target_sample_rate=16000
    )
    assert mono_16k.dtype == np.int16
    assert len(mono_16k) == 160
    assert abs(int(mono_16k[0]) - 16383) <= 2

    stream = ProcessAudioStream(pid=12345, target_sample_rate=16000)
    stream._on_data(stereo_48k.tobytes(), 480)
    chunk, rms = stream.read_16k()
    assert len(chunk) == 160
    assert rms > 10000.0

    # Ensure list_audio_apps returns a list of dicts cleanly
    apps = list_audio_apps()
    assert isinstance(apps, list)
