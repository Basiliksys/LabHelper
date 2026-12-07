import time

from labdefense.ai_assistant import AIAssistant, DEFAULT_FALLBACK_ORDER, MODEL_CONFIGS
from labdefense.config import SUPPORTED_MODELS
from tests.conftest import FakeChunk, make_assistant


def test_fallback_chains_all_models():
    for model_id in SUPPORTED_MODELS:
        assistant = AIAssistant(api_key="dummy-key", model_name=model_id)
        chain = assistant._get_fallback_chain()
        assert chain[0] == (model_id, MODEL_CONFIGS[model_id])
        models_in_chain = [m for m, _ in chain]
        assert len(models_in_chain) == len(set(models_in_chain))
        assert set(models_in_chain) == set(DEFAULT_FALLBACK_ORDER)


def test_404_switches_immediately():
    a = make_assistant(
        "gemini-4-hydrogen",
        lambda m, cfg, calls: (_ for _ in ()).throw(RuntimeError("404 NOT_FOUND"))
        if m == "gemini-4-hydrogen"
        else iter([FakeChunk("OK from " + m)]),
    )
    res = a.ask_question("Тест 404")
    assert res == "OK from gemini-3.5-flash-lite"
    assert [m for m, _ in a.client.models.calls] == ["gemini-4-hydrogen", "gemini-3.5-flash-lite"]
    assert a.last_used_model == "gemini-3.5-flash-lite"


def test_429_switches_immediately_without_retries():
    a = make_assistant(
        "gemini-3.5-flash-lite",
        lambda m, cfg, calls: (_ for _ in ()).throw(RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded"))
        if m in ("gemini-3.5-flash-lite", "gemini-3.6-flash")
        else iter([FakeChunk("OK from " + m)]),
    )
    res = a.ask_question("Тест 429")
    assert res == "OK from gemini-3.5-flash"
    assert [m for m, _ in a.client.models.calls] == [
        "gemini-3.5-flash-lite",
        "gemini-3.6-flash",
        "gemini-3.5-flash",
    ]


def test_400_thinking_recovery_and_fallback():
    a = make_assistant(
        "gemini-3.8-flash",
        lambda m, cfg, calls: (_ for _ in ()).throw(RuntimeError("400 INVALID_ARGUMENT thinking_level"))
        if getattr(cfg, "thinking_config", None) is not None and m == "gemini-3.8-flash"
        else iter([FakeChunk("Recovered without thinking")]),
    )
    res = a.ask_question("Тест 400 recovery")
    assert res == "Recovered without thinking"
    assert len(a.client.models.calls) == 2
    assert a.client.models.calls[0][1] is not None
    assert a.client.models.calls[1][1] is None

    a2 = make_assistant(
        "gemini-3.8-flash",
        lambda m, cfg, calls: (_ for _ in ()).throw(RuntimeError("400 INVALID_ARGUMENT unsupported"))
        if m == "gemini-3.8-flash"
        else iter([FakeChunk("Fallback after 400")]),
    )
    res2 = a2.ask_question("Тест 400 persistent")
    assert res2 == "Fallback after 400"
    assert [m for m, _ in a2.client.models.calls] == [
        "gemini-3.8-flash",
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
    ]


def test_503_immediate_switch_and_cooldown_skip():
    a = make_assistant(
        "gemini-3.6-flash",
        lambda m, cfg, calls: (_ for _ in ()).throw(RuntimeError("503 UNAVAILABLE"))
        if m == "gemini-3.6-flash"
        else iter([FakeChunk("Fallback after 503")]),
    )
    res = a.ask_question("Тест 503")
    assert res == "Fallback after 503"
    assert [m for m, _ in a.client.models.calls] == ["gemini-3.6-flash", "gemini-3.5-flash-lite"]

    a.client.models.calls.clear()
    res2 = a.ask_question("Тест cooldown skip")
    assert res2 == "Fallback after 503"
    assert [m for m, _ in a.client.models.calls] == ["gemini-3.5-flash-lite"]


def test_hedged_fallback_when_primary_hangs():
    def slow_primary(m, cfg, calls):
        if m == "gemini-3.5-flash-lite":
            time.sleep(1.0)
            return iter([FakeChunk("Too late")])
        return iter([FakeChunk("Fast hedged winner")])

    a = make_assistant("gemini-3.5-flash-lite", slow_primary)
    a.hedge_delay_sec = 0.08
    t0 = time.monotonic()
    res = a.ask_question("Тест hedged")
    assert res == "Fast hedged winner"
    assert (time.monotonic() - t0) < 0.6


def test_non_blocking_return_when_secondary_hangs():
    def slow_secondary(m, cfg, calls):
        if m == "gemini-3.5-flash-lite":
            time.sleep(0.12)
            return iter([FakeChunk("Winner from primary")])
        time.sleep(2.5)
        return iter([FakeChunk("Hanging secondary")])

    a = make_assistant("gemini-3.5-flash-lite", slow_secondary)
    a.hedge_delay_sec = 0.05
    t0 = time.monotonic()
    res = a.ask_question("Тест non-blocking")
    assert res == "Winner from primary"
    assert (time.monotonic() - t0) < 0.6


def test_401_fails_immediately():
    a = make_assistant(
        "gemini-3.5-flash-lite",
        lambda m, cfg, calls: (_ for _ in ()).throw(RuntimeError("401 UNAUTHENTICATED API_KEY_INVALID")),
    )
    res = a.ask_question("Тест 401")
    assert "Недійсний Gemini API Key" in res
    assert len(a.client.models.calls) == 1


def test_long_cooldown_on_404_and_free_tier_zero_quota():
    a = make_assistant(
        "gemini-3.5-flash-lite",
        lambda m, cfg, calls: iter([FakeChunk("OK")]),
    )
    a.router._mark_model_cooldown(
        "gemini-4-hydrogen",
        "switch_model",
        "429 RESOURCE_EXHAUSTED limit: 0 free_tier retryDelay: '60725s'",
    )
    remaining_429 = a._model_cooldowns["gemini-4-hydrogen"] - time.monotonic()
    assert remaining_429 >= 50000.0
    assert "gemini-4-hydrogen" not in [m for m, _ in a._get_fallback_chain()]

    a.router._mark_model_cooldown(
        "gemini-4-argon",
        "switch_model",
        "404 NOT_FOUND no longer available to new users",
    )
    remaining_404 = a._model_cooldowns["gemini-4-argon"] - time.monotonic()
    assert remaining_404 >= 80000.0
    assert "gemini-4-argon" not in [m for m, _ in a._get_fallback_chain()]
