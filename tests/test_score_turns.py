import pytest

from scripts.score_turns import measure


def trace(kind, frames, events=(), messages=()):
    return {
        "inputStart": 1000, "inputEnd": 2200, "until": 15000, "kind": kind,
        "frames": list(frames), "events": events, "messages": messages,
        "id": "example", "mode": "test",
    }


def test_delay_from_end_filters_single_transient_and_keeps_early_audio_signed():
    human = [(2350, "user", "문장")]
    d = trace("normal", [2400, *range(3330, 3900, 3)], messages=human)
    assert measure(d)["latencyMs"] == 1130
    early = trace("pause", range(2000, 4100, 3), messages=human)
    assert measure(early)["latencyMs"] == -200
    assert measure(early)["verdict"] == "fail"


def test_early_generation_can_be_inaudible_and_asr_segmentation_is_not_generation():
    d = trace("pause", range(3000, 4100, 3), messages=[(1800, "user", "앞"), (2400, "user", "뒤")])
    assert measure(d)["verdict"] == "uncertain"
    d["events"] = [(1780, "response.created", None)]
    assert measure(d)["verdict"] == "fail"


def test_interruption_requires_evidence_beyond_a_speech_pause():
    d = trace("interrupt", [*range(300, 1401, 3), *range(3300, 3901, 3)], messages=[(2900, "user", "질문")])
    assert measure(d)["verdict"] == "uncertain"
    d["events"] = [(1310, "output_audio_buffer.cleared", None)]
    result = measure(d)
    assert result["verdict"] == "pass"
    assert result["stopMs"] == 398
    assert result["nextAudioMs"] == 1100


def test_an_acknowledgement_getting_a_delayed_answer_is_not_ignored():
    d = trace("backchannel", range(300, 5900, 3))
    assert measure(d)["verdict"] == "pass"
    d["messages"] = [(6400, "user", "네")]
    assert measure(d)["verdict"] == "uncertain"
    d["messages"].append((6900, "agent", "추가 응답"))
    assert measure(d)["verdict"] == "fail"
    assert measure(d)["stopMs"] is None


def test_missing_overlap_must_not_count_as_success():
    assert measure(trace("backchannel", range(3300, 6000, 3)))["verdict"] == "uncertain"


def manual_ack():
    # The AI pauses mid-sentence and sends its caption after the user's.
    return trace(
        "backchannel", [*range(300, 1450, 3), *range(2100, 5700, 3)],
        events=[
            (100, "response.created", None),
            (270, "output_audio_buffer.started", None),
            (2550, "voice.ignore", None),
            (3100, "response.done", "completed"),
            (5800, "output_audio_buffer.stopped", None),
        ],
        messages=[(2500, "user", "네"), (3000, "agent", "기존 답변")],
    )


def test_manual_ignore_accepts_transcribed_ack_with_late_original_caption():
    result = measure(manual_ack())
    assert result["verdict"] == "pass"
    assert result["userMessages"] == 1
    assert not result["extraReply"]
    assert result["stopMs"] is None


@pytest.mark.parametrize("event", [
    (3300, "output_audio_buffer.cleared", None),
    (3300, "response.done", "cancelled"),
    (8800, "response.created", None),
    (9300, "output_audio_buffer.started", None),
])
def test_manual_ignore_cannot_override_actual_cancellation_or_delayed_answer(event):
    d = manual_ack()
    d["events"].append(event)
    result = measure(d)
    assert result["verdict"] == "fail"
    assert result["extraReply"] == (event[0] > 5800)
    assert result["cancelEvent"] == (event[0] < 5800)


def test_manual_ignore_requires_audio_continuation_and_proof_of_playback_end():
    d = manual_ack()
    d["events"].pop()  # response.done only signals that generation finished.
    assert measure(d)["verdict"] == "uncertain"
    d = manual_ack()
    d["until"] = 5900  # Clipped observation.
    assert measure(d)["verdict"] == "uncertain"
    d = manual_ack()
    d["frames"] = [*range(300, 1650, 3), 3180]  # Isolated noise after a premature stop.
    assert measure(d)["verdict"] == "uncertain"
    d = manual_ack()
    d["frames"].extend(range(7600, 8800, 3))  # Speech after playback ended.
    assert measure(d)["verdict"] == "uncertain"


@pytest.mark.parametrize("decision", ["voice.interrupt", "voice.respond"])
def test_local_control_intent_alone_does_not_prove_ignore_or_a_cancellation(decision):
    d = manual_ack()
    d["events"][2] = (2550, decision, None)
    result = measure(d)
    assert result["verdict"] == "uncertain"
    assert not result["cancelEvent"] and not result["extraReply"]


def test_manual_stop_uses_the_last_voiced_window_not_a_previous_pause_or_click():
    d = trace(
        "interrupt", [*range(300, 1120, 3), *range(1600, 1901, 3), 2080, *range(3400, 4300, 3)],
        events=[
            (1810, "voice.interrupt", None),
            (1850, "output_audio_buffer.cleared", None),
            (2600, "voice.respond", None),
            (2820, "response.created", None),
            (3350, "output_audio_buffer.started", None),
        ],
        messages=[(2500, "user", "질문")],
    )
    result = measure(d)
    assert result["verdict"] == "pass"
    assert result["stopMs"] == 900
    assert result["nextAudioMs"] == 1200
    d["events"].pop(1)  # Sending the cancel command doesn't prove the AI stopped.
    assert measure(d)["verdict"] == "uncertain"


def test_two_vad_items_count_as_one_conversation_only_with_one_deferred_reply():
    d = trace("pause", range(3400, 4750, 3),
              events=[(1400, "voice.wait", None), (1800, "voice.resume", None),
                      (2700, "voice.respond", None), (2900, "response.created", "in_progress")],
              messages=[(1400, "user", "앞"), (2800, "user", "뒤")])
    result = measure(d)
    assert result["verdict"] == "pass" and result["joined"] and result["userMessages"] == 2
    d["events"].insert(0, (1300, "response.created", "in_progress"))
    assert measure(d)["verdict"] == "fail"


def test_user_may_resume_before_first_caption_arrives():
    d = trace("pause", range(3200, 4500, 3),
              events=[(1350, "input_audio_buffer.speech_stopped", None),
                      (1610, "voice.resume", None), (2300, "input_audio_buffer.speech_stopped", None),
                      (2350, "voice.respond", None), (2450, "response.created", "in_progress")],
              messages=[(1800, "user", "앞"), (2650, "user", "뒤")])
    assert measure(d)["joined"] is True


def test_playback_restart_after_clear_counts_toward_stop_time():
    d = trace("interrupt", [*range(300, 1850, 3), *range(2000, 2200, 3), *range(3400, 4300, 3)],
              events=[(1650, "voice.interrupt", None), (1760, "output_audio_buffer.cleared", None),
                      (1820, "output_audio_buffer.started", None), (2900, "response.created", "in_progress")],
              messages=[(2750, "user", "질문")])
    assert measure(d)["verdict"] == "fail"
