"""Recording observations must not become browser verdicts or count synthetic edits."""
from scripts.recorded_turns import observe, summarize, events
from scripts.render_turn_report import recording_score


def case(kind, speech=None):
    return {"id": "test", "kind": kind, "original": {"call": "A", "startMs": 2000},
            "speech": speech or [[0, 500]]}


def test_edited_pauses_and_replayed_overlaps_have_no_observation():
    edited = dict(case("pause"), original=None)
    assert observe(edited, {})["observed"] is None
    for kind in ("interrupt", "backchannel"):
        row = observe(case(kind), {"A": {"human": [[2000, 2500]], "ai": [[0, 1400], [4000, 6000]]}})
        assert row["observed"] is None and "audioEndMs" not in row


def test_resuming_after_a_pause_counts_from_the_second_endpoint():
    trial = case("pause", [[0, 500], [2500, 3000]])
    call = {"human": [[2000, 2500], [4500, 5000]], "ai": [[6200, 7000]]}
    row = observe(trial, {"A": call})
    assert row["observed"] and row["latencyMs"] == 1200 and row["activity"] == [[4200, 5000]]
    call["ai"] = [[3800, 4200]]
    row = observe(trial, {"A": call})
    assert not row["observed"] and row["latencyMs"] == -1200


def test_ai_end_is_relative_to_start_for_interrupt_and_end_for_backchannel():
    calls = {"A": {"human": [[2000, 2500]], "ai": [[0, 3000]]}}
    i, b = (observe(case(k), calls) for k in ("interrupt", "backchannel"))
    assert i["observed"] and i["audioEndMs"] == 1000
    assert not b["observed"] and b["tailMs"] == 500
    assert "verdict" not in i and "stopMs" not in i
    calls["A"]["ai"][0][1] = 3100
    assert observe(case("backchannel"), calls)["observed"]
    assert not observe(case("interrupt"), calls)["observed"]


def test_normal_gap_and_recording_score_exclude_unmatched_cases():
    calls = {"A": {"human": [[2000, 2500]], "ai": [[5400, 7500]]}}
    row = observe(case("normal"), calls)
    assert row["latencyMs"] == 2900
    table = recording_score({"name": "AA", "rows": [row, observe(case("interrupt"), calls)]})
    assert "2,900" in table and table.count(" / 1") == 1


def test_all_calls_are_counted_separately_from_selected_cases():
    call = {"responses": [{"status": "overlap"}, {"status": "clean", "gap_ms": 3000,
            "human": [100, 500]}], "resumptions": [
        {"before": [0, 1000], "after": [2980, 3500], "pause_ms": 1980, "ai_start_ms": 3000},
        {"before": [3000, 4000], "after": [6000, 6500], "pause_ms": 2000, "ai_start_ms": None}],
        "overlaps": [{"kind": "edge"}, {"kind": "sustained_human", "human": [8000, 9300],
                                        "ai_end_from_human_start_ms": 580}]}
    stats = summarize(list(events({"A": call})))
    assert stats["normalN"] == 1 and stats["medianMs"] == 3000
    assert stats["pause"] == [1, 2] and stats["shortPause"] == [0, 1] and stats["longPause"] == [1, 1]
    assert stats["sustained"] == [1, 1] and stats["audioEndMs"] == 580 and stats["brief"] == [0, 0]
