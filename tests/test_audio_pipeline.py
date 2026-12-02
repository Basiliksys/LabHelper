import numpy as np

from labdefense.audio_capture import compute_adaptive_silence_duration, select_active_chunk


def test_adaptive_silence_duration():
    assert compute_adaptive_silence_duration(0.55, 1.0) == 0.55
    assert compute_adaptive_silence_duration(0.55, 3.0) == 0.55
    assert abs(compute_adaptive_silence_duration(0.55, 7.0) - 0.70) < 1e-6
    assert compute_adaptive_silence_duration(0.55, 30.0) == 1.0


def test_select_active_chunk_ignores_mic_when_loopback_available():
    lb = np.ones(160, dtype=np.int16) * 50
    mic = np.ones(160, dtype=np.int16) * 900  # Loud user speech on mic
    fallback = np.zeros(160, dtype=np.int16)
    readings = {"loopback": (lb, 50.0), "mic": (mic, 900.0)}

    chunk, rms, tag = select_active_chunk("both", readings, has_loopback=True, fallback_chunk=fallback)
    assert tag == "loopback"
    assert rms == 50.0
    assert np.array_equal(chunk, lb)

    # Without loopback, 'both' falls back to mic
    chunk2, rms2, tag2 = select_active_chunk("both", {"mic": (mic, 900.0)}, has_loopback=False, fallback_chunk=fallback)
    assert tag2 == "mic"
    assert rms2 == 900.0

    # Explicit 'mic' mode uses mic even if loopback exists
    chunk3, rms3, tag3 = select_active_chunk("mic", readings, has_loopback=True, fallback_chunk=fallback)
    assert tag3 == "mic"
    assert rms3 == 900.0
