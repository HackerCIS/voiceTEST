import pytest

from scripts.bargein_compare import evaluate


def speech(start, end):
    return list(range(start, end, 5))


def sohri(events=(), users=(), frames=(), **extra):
    return {
        "id": "I1", "mode": "sohri", "kind": "interrupt", "inputStart": 1000, "inputEnd": 3000, "until": 12000,
        "frames": list(frames), "events": [[t, name, value] for t, name, value in events],
        "messages": [[t, "user", ""] for t in users], **extra,
    }


ABORT = [(2600, "sohri.tts_stream_aborted", None), (4500, "response.created", "in_progress")]


def test_a_slow_barge_in_is_accepted_and_timed():
    frames = speech(0, 2650) + speech(7000, 9000)
    result = evaluate(sohri(ABORT, [4490], frames))
    assert result["verdict"] == "pass"
    assert result["stopMs"] == pytest.approx(1650, abs=10)
    assert result["nextAudioMs"] == 4000


def test_talking_over_the_user_or_dropping_the_request_fails():
    assert evaluate(sohri([], [], speech(0, 9000)))["verdict"] == "fail"
    assert evaluate(sohri(ABORT[:1], [], speech(0, 2650)))["verdict"] == "fail"


def test_half_duplex_reply_after_its_own_answer_ends_is_not_a_barge_in():
    events = [(4500, "response.created", "in_progress")]
    result = evaluate(sohri(events, [4490], speech(0, 2650) + speech(7000, 9000)))
    assert result["verdict"] == "fail" and result["stopMs"] is None


def test_only_a_short_pause_in_the_answer_counts_as_overlap():
    tail = speech(7000, 9000)
    short = evaluate(sohri(ABORT, [4490], speech(0, 800) + speech(1200, 2650) + tail))
    long = evaluate(sohri(ABORT, [4490], speech(0, 700) + speech(1200, 2650) + tail))
    assert (short["verdict"], long["verdict"]) == ("pass", "uncertain")


def test_mago_backchannel_must_leave_the_answer_playing_without_a_late_reply():
    base = {"kind": "backchannel", "inputEnd": 1300}
    assert evaluate(sohri([], [], speech(0, 6000), **base))["verdict"] == "pass"
    late = sohri([], [6200], speech(0, 6000), **base)
    late["messages"].append([9000, "agent", ""])
    assert evaluate(late)["verdict"] == "fail"


def test_a_paused_answer_may_end_later_than_the_server_but_must_come_back():
    # Mode 02 paused for 1500 ms, so the audible answer ends 1500 ms after the server's event.
    events = [(1800, "voice.pause", None), (3300, "voice.ignore", None), (6000, "output_audio_buffer.stopped", None)]
    case = {"mode": "openai_realtime", "profile": "adaptive_server", "kind": "backchannel", "inputEnd": 2200}
    before, after = speech(0, 1800), speech(3300, 7500)
    assert evaluate(sohri(events, [3300], before + after, **case))["verdict"] == "pass"
    assert evaluate(sohri(events, [3300], before, **case))["verdict"] != "pass"
    replied = [*events, (3400, "response.created", "in_progress")]
    assert evaluate(sohri(replied, [3300], before + after, **case))["verdict"] == "fail"
