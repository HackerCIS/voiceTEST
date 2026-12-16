"""No recordings or service credentials are used by these tests."""
from scripts.interrupt_retest import evaluate


def trace():
    return dict(
        inputStart=1000, inputEnd=2200, until=8500, kind="interrupt",
        profile="adaptive", id="I", mode="openai_realtime", quickInterrupt=True,
        frames=[*range(300, 1781, 3), *range(3700, 6000, 3)],
        playbackFrames=[*range(300, 1551, 3), *range(3700, 6000, 3)],
        messages=[(3200, "user", "질문")],
        events=[(1545, "voice.interrupt", None), (1670, "output_audio_buffer.cleared", None),
                (3000, "voice.respond", None), (3200, "response.created", "in_progress")],
    )


def test_two_clocks_share_the_input_onset_and_keep_the_measured_output():
    result = evaluate(trace())
    assert result["verdict"] == "pass"
    assert result["stopMs"] == 548
    assert result["remoteMs"] == 779
    assert result["clearMs"] == 670 and result["decisionMs"] == 545
    assert result["nextAudioMs"] == 1500


def test_muting_the_followup_cannot_pass():
    row = trace()
    row["playbackFrames"] = list(range(300, 1551, 3))
    assert evaluate(row)["verdict"] == "fail"


def test_ack_with_a_hidden_drop_is_not_ignored():
    row = trace()
    row.update(kind="backchannel", events=[(2500, "voice.ignore", None),
               (7200, "output_audio_buffer.stopped", None)], frames=list(range(300, 7100, 3)))
    assert evaluate(row)["verdict"] == "fail"
    row["playbackFrames"] = row["frames"]
    assert evaluate(row)["verdict"] == "pass"


def test_include_slow_stops_in_reported_durations():
    row = trace()
    row["playbackFrames"] = row["frames"] = [*range(300, 2100, 3), *range(3700, 6000, 3)]
    result = evaluate(row)
    assert result["verdict"] == "fail" and result["stopMs"] == 1097
