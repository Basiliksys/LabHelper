import numpy as np

from labdefense.audio_capture import compute_adaptive_silence_duration, select_active_chunk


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
