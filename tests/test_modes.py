import threading
import time

from tests.conftest import FakeChunk, make_assistant


def test_dub_mode_omits_lab_context():
    a = make_assistant(
        "gemini-3.5-flash-lite",
        lambda m, cfg, calls: iter([FakeChunk("Дубляж ок")]),
        mode="dub",
    )
    a.set_context("=== [FILE] secret.py ===\n1: x = 1", pdf_bytes=b"%PDF-1.4")
    dub_prompt = a._build_system_prompt(mode="dub")
    assert "МАТЕРІАЛИ ЛАБОРАТОРНОЇ" not in dub_prompt
    assert "secret.py" not in dub_prompt
    assert a.ask_question("Що таке поліморфізм?", mode="dub") == "Дубляж ок"


def test_defense_without_files_uses_dub_prompt():
    a = make_assistant(
        "gemini-3.5-flash-lite",
        lambda m, cfg, calls: iter([FakeChunk("Усна відповідь")]),
        mode="defense",
    )
    prompt = a._build_system_prompt(mode="defense")
    assert "МАТЕРІАЛИ ЛАБОРАТОРНОЇ" not in prompt
    assert a.ask_question("Що таке стек?", mode="defense") == "Усна відповідь"
    assert a.generate_expected_questions() == "Усна відповідь"
    assert a.generate_lab_summary() == "Усна відповідь"


def test_quick_helpers_and_code_review():
    a = make_assistant(
        "gemini-3.5-flash-lite",
        lambda m, cfg, calls: iter([FakeChunk("Аналіз готовий")]),
    )
    assert "Спочатку вкажіть папку" in a.generate_expected_questions()
    assert "Спочатку вкажіть папку" in a.generate_lab_summary()
    assert "Спочатку вкажіть папку" in a.generate_code_review()

    a.set_context("=== [FILE] app.py ===\n1: def hello(): return 42")
    assert a.generate_expected_questions() == "Аналіз готовий"
    assert a.generate_lab_summary() == "Аналіз готовий"
    assert a.generate_code_review() == "Аналіз готовий"


def test_cancel_current_preempts_slow_audio():
    def slow_audio(m, cfg, calls):
        time.sleep(0.25)
        yield FakeChunk("Chunk 1")
        time.sleep(0.25)
        yield FakeChunk("Chunk 2")

    a = make_assistant("gemini-3.5-flash-lite", slow_audio, mode="defense")
    res_holder = {}
    t = threading.Thread(
        target=lambda: res_holder.setdefault("ans", a.answer_audio_question(b"RIFF....")),
        daemon=True,
    )
    t.start()
    time.sleep(0.05)
    a.cancel_current()
    t.join(timeout=2.0)
    assert res_holder.get("ans") == "[CANCELLED]"


def test_transcribe_audio_returns_text_without_mutating_history():
    a = make_assistant(
        "gemini-3.5-flash-lite",
        lambda m, cfg, calls: iter([FakeChunk("  Що таке поліморфізм?  ")]),
        mode="defense",
    )
    a.history.append("Попередня відповідь")
    text = a.transcribe_audio(b"RIFF....")
    assert text == "Що таке поліморфізм?"
    assert list(a.history) == ["Попередня відповідь"]
    assert a.transcribe_audio(b"") == ""


def test_high_priority_flag_lifecycle():
    a = make_assistant(
        "gemini-3.5-flash-lite",
        lambda m, cfg, calls: iter([FakeChunk("Ок")]),
    )
    assert a.is_high_priority_active is False
    gen_id = a._begin_generation(high_priority=True)
    assert a.is_high_priority_active is True
    a._finish_generation(gen_id)
    assert a.is_high_priority_active is False
