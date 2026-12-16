"""The pairing logic runs without audio packages or real recordings."""
from scripts.call_timing import _spans, analyze


def test_spans_keep_boundaries_bridge_short_gaps_and_remove_clicks():
    mask = [1, 0, 0, 1, 1, 0, 1, 0, 0, 1, 1]
    assert _spans(mask, step=10, bridge=10, minimum=20) == [(30, 70), (90, 110)]


def test_each_clean_gap_uses_the_last_endpoint_and_skips_greetings_and_followups():
    result = analyze(
        [(3000, 4000), (5200, 6200), (14500, 15500)],
        [(0, 2500), (8100, 11000), (12000, 14000)],
        16000,
    )
    assert result["clean_n"] == 1
    assert result["median_ms"] == result["p95_ms"] == 1900
    assert result["resumptions"][0]["ai_start_ms"] is None


def test_short_ai_ambiguous_overlaps_and_late_restarts_are_not_clean_responses():
    result = analyze(
        [(0, 500), (3000, 4000), (5500, 6000), (9500, 10500), (16000, 17000)],
        [(1000, 1500), (5400, 6800), (9900, 13000), (53000, 54000)],
        55000,
    )
    assert [r["status"] for r in result["responses"]] == [
        "short_ai", "near_simultaneous", "overlap", "late",
    ]
    assert result["median_ms"] is None
    assert result["p95_ms"] is None
    assert result["quiet_ai_30s"] == [(13000, 53000)]
    assert result["resumptions"][0]["ai_from_restart_ms"] == -100
    assert [row["kind"] for row in result["overlaps"]] == ["edge", "ai_during_human"]


def test_short_and_sustained_overlaps_use_onset_and_tail_not_inferred_intent():
    result = analyze([(800, 1200), (3100, 4900)], [(0, 3650)], 5400)
    short, sustained = result["overlaps"]
    assert short["kind"] == "brief_human"
    assert short["ai_tail_ms"] == 2450
    assert sustained["kind"] == "sustained_human"
    assert sustained["ai_end_from_human_start_ms"] == 550
    assert sustained["ai_tail_ms"] == -1250
