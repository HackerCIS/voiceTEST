"""Test paired mode 02 speed scoring with fabricated traces only."""
import copy
import json

import pytest

from scripts.speed_retest import evaluate, export, load_pairs, summarize


def trace(kind="normal"):
    row = dict(mode="openai_realtime", id="N1", kind=kind, profile="adaptive", quickInterrupt=True,
               inputStart=1000, inputEnd=2200, until=9000, frames=list(range(4060, 6000, 3)),
               playbackFrames=list(range(4200, 6000, 3)), messages=[(2600, "user", "private_payload")],
               events=[(2400, "input_audio_buffer.speech_stopped", None), (2800, "voice.respond", None),
                       (2900, "response.created", None)])
    if kind == "interrupt":
        row.update(id="I1", frames=[*range(300, 1781, 3), *row["frames"]],
                   playbackFrames=[*range(300, 1551, 3), *row["playbackFrames"]],
                   events=[(1545, "voice.interrupt", None), (1670, "output_audio_buffer.cleared", None),
                           *row["events"]])
    return row


@pytest.mark.parametrize("kind", ["normal", "pause"])
def test_join_uses_one_reply_and_post_gain_audio(kind):
    row = trace(kind)
    row["events"][:0] = [(1450, "input_audio_buffer.speech_stopped", None), (1650, "voice.resume", None)]
    row["messages"].insert(0, (1600, "user", "private_payload"))
    original = copy.deepcopy(row)
    result = evaluate(row)
    assert row == original
    assert result["kind"] == kind and result["verdict"] == "pass" and result["joinedCount"] == 1
    assert result["latencyMs"] == 2000
    assert [result[k] for k in ("vadMs", "waitMs", "firstAudioMs")] == [200, 400, 1400]
    row["events"].insert(0, (1430, "voice.respond", None))
    assert evaluate(row)["verdict"] == "fail"


def test_missing_output_or_unconfirmed_overlap_rejected():
    with pytest.raises(ValueError, match="playbackFrames"):
        evaluate({**trace(), "playbackFrames": []})
    with pytest.raises(ValueError, match="overlap"):
        evaluate({**trace(), "kind": "interrupt"})


def test_include_failures_and_nearest_rank():
    rows = []
    for label in ("base", "candidate"):
        rows.extend(dict(evaluate(trace()), variant=label, run=i, latencyMs=1000+i*200)
                    for i in range(1, 11))
        rows.append(dict(evaluate(trace("interrupt")), variant=label, run=1, verdict="fail"))
    before, after = summarize(rows, [], selected="candidate")["variants"]
    assert before["n"] == 11 and before["under2"] == [5, 10]
    assert before["medianMs"] == 2100 and before["p90Ms"] == 2800
    assert before["interrupt"] == [0, 1] and before["stopMs"] == 548
    assert after["selected"] and not before["selected"]


def test_pair_matching_normal_only_repeats_and_private_export(tmp_path):
    cases = [dict(id="N1", kind="normal", label="일반", source="A"),
             dict(id="I1", kind="interrupt", label="끼어들기", source="B")]
    for run in (1, 2):
        for label, profile in (("base", "adaptive"), ("fast", "adaptive_server")):
            folder = tmp_path / f"{label}{run}"
            folder.mkdir()
            for c in cases[:2 if run == 1 else 1]:
                value = {**trace(c["kind"]), "profile": profile}
                (folder / f'openai_realtime-{c["id"]}.json').write_text(json.dumps(value))
    models = [dict(id="m", name="model", description="settings")]
    doc = dict(title="test", intro="test", date="", models=models, profiles=models, cases=cases,
               rows=[], methods=[], findings=[], original=[], limitations=[], preserved="before")
    output = tmp_path / "reports"
    output.mkdir()
    for name in ("openai-turns", "comparison"):
        (output / f"{name}.json").write_text(json.dumps(doc))
    section = export(tmp_path, output, "fast", dict(selected="base", intro="test", notes=[]))
    assert section["variants"][0]["n"] == 3 and "2회차" in section["cases"][0]["values"][0]
    assert json.loads((output / "comparison.json").read_text())["preserved"] == "before"
    assert len((output / "speed-retest.csv").read_text().splitlines()) == 7
    assert all("private_payload" not in p.read_text() for p in output.iterdir())
    sample = tmp_path / "fast2" / "openai_realtime-N1.json"
    changed = json.loads(sample.read_text())
    changed["vad"] = {"type":"server_vad", "silence_duration_ms":240}
    sample.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="Inconsistent session configuration"):
        load_pairs(tmp_path, cases, "fast")
    sample.write_text(json.dumps(trace()))
    with pytest.raises(ValueError, match="configuration"):
        load_pairs(tmp_path, cases, "fast")
    sample.unlink()
    with pytest.raises(ValueError, match="mismatched"):
        load_pairs(tmp_path, cases, "fast")
