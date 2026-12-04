import math
import numpy as np

from labdefense.audio_capture import AudioCapture, compute_adaptive_silence_duration, select_active_chunk


def test_adaptive_silence_duration():
    assert compute_adaptive_silence_duration(0.55, 1.0) == 0.55
    assert compute_adaptive_silence_duration(0.55, 3.0) == 0.55
    assert abs(compute_adaptive_silence_duration(0.55, 7.0) - 0.70) < 1e-6
    assert compute_adaptive_silence_duration(0.55, 30.0) == 1.0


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
