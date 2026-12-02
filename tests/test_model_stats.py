from labdefense.model_stats import ModelStats
from tests.conftest import FakeChunk, make_assistant


def test_ewma_ranking_and_primary_bonus(tmp_path):
    stats_file = tmp_path / "model_stats.json"
    stats = ModelStats(stats_path=stats_file)

    order = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.6-flash"]
    # Cold start preserves original order
    assert stats.rank_models(order, primary="gemini-3.5-flash-lite") == order

    now = 10000.0
    # Primary is slightly slower (1.2s) than 3.1-flash-lite (1.1s), but 0.85 bonus keeps primary #1
    stats.record_success("gemini-3.5-flash-lite", ttft=1.2, total=1.8, now=now)
    stats.record_success("gemini-3.1-flash-lite", ttft=1.1, total=1.7, now=now)
    ranked = stats.rank_models(order, primary="gemini-3.5-flash-lite", now=now)
    assert ranked[0] == "gemini-3.5-flash-lite"

    # If primary becomes very slow / failing, fast healthy backup moves to #1
    stats.record_failure("gemini-3.5-flash-lite", "overload", now=now)
    stats.record_failure("gemini-3.5-flash-lite", "overload", now=now + 1.0)
    ranked2 = stats.rank_models(order, primary="gemini-3.5-flash-lite", now=now + 2.0)
    assert ranked2[0] == "gemini-3.1-flash-lite"

    # Persistence across reload
    stats_reloaded = ModelStats(stats_path=stats_file)
    assert stats_reloaded.rank_models(order, primary="gemini-3.5-flash-lite", now=now + 2.0)[0] == "gemini-3.1-flash-lite"

    # Old failures decay over time (after 1 hour)
    ranked_decayed = stats.rank_models(order, primary="gemini-3.5-flash-lite", now=now + 3600.0)
    assert ranked_decayed[0] == "gemini-3.5-flash-lite"

    # Reset clears file and stats
    stats.reset()
    assert not stats_file.exists()
    assert stats.rank_models(order, primary="gemini-3.5-flash-lite") == order


def test_router_records_stats_on_requests(tmp_path):
    stats = ModelStats(stats_path=tmp_path / "stats.json")
    a = make_assistant(
        "gemini-3.6-flash",
        lambda m, cfg, calls: (_ for _ in ()).throw(RuntimeError("503 UNAVAILABLE"))
        if m == "gemini-3.6-flash"
        else iter([FakeChunk("OK")]),
        stats=stats,
    )
    res = a.ask_question("Тест статистики")
    assert res == "OK"
    assert stats._data["gemini-3.6-flash"]["fail_overload"] == 1
    assert stats._data["gemini-3.5-flash-lite"]["success_count"] == 1
