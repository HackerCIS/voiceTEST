"""Exercise mode 04 with real SDK message framing and synthetic 8 kHz audio."""

import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("clawops.agent")
pytest.importorskip("openai")
from openai.resources.realtime.realtime import AsyncRealtimeConnection

from app import clawops_realtime as phone


VAD = {
    "type": "server_vad", "threshold": 0.45, "prefix_padding_ms": 300,
    "silence_duration_ms": 120, "create_response": False, "interrupt_response": False,
}
# 160 μ-law samples per 20 ms. Alternating polarities give zero mean.
STRONG = bytes([0xB0, 0x30]) * 80  # -18.5 dBFS
SOFT = bytes([0xDE, 0x5E]) * 80  # -37.7 dBFS
SILENCE = b"\xff" * 160


class Phone:
    """In-memory OpenAI WebSocket and ClawOps call. No dialer or API clients."""

    def __init__(self, monkeypatch, *, adaptive=True):
        self.ms = 0
        monkeypatch.setattr(phone, "time", SimpleNamespace(monotonic=lambda: 100 + self.ms / 1000))
        self.sent = []
        self.reply_sent = asyncio.Event()
        self.call = SimpleNamespace(call_id="mock", direction="inbound", send_audio=AsyncMock(),
                                    clear_audio=AsyncMock(), _emit=AsyncMock())
        self.socket = SimpleNamespace(send=self.send, recv=self.recv, close=AsyncMock())
        self.connection = AsyncRealtimeConnection(self.socket)
        self.rt = phone.PhoneOpenAIRealtime(
            api_key="test-only", model="gpt-realtime-2.1", voice="cedar", greeting=False,
            adaptive=adaptive, transcription_model="gpt-transcribe",
            turn_detection=VAD.copy() if adaptive else None,
        )
        monkeypatch.setattr(self.rt, "_open_connection", AsyncMock(return_value=self.connection))

    async def send(self, raw):
        event = json.loads(raw)
        self.sent.append(event)
        if event["type"] == "response.create":
            self.reply_sent.set()

    async def recv(self, **kwargs):
        # Tests deliver parsed events synchronously via event() for deterministic order.
        await asyncio.Future()

    def commands(self, kind):
        return [m for m in self.sent if m["type"] == kind]

    async def __aenter__(self):
        self.before = asyncio.all_tasks()
        await self.rt.prewarm()
        await self.rt.attach(self.call)
        return self

    async def __aexit__(self, *exc):
        await self.rt.stop()
        await asyncio.sleep(0)
        self.socket.close.assert_awaited_once()
        assert not (asyncio.all_tasks() - self.before), "A timer or receive task survived stop()"

    async def event(self, kind, **fields):
        event = self.connection.parse_event(json.dumps(dict(type=kind, **fields)))
        await self.rt._handle_event(event)

    async def frames(self, duration_ms, frame=STRONG):
        for _ in range(duration_ms // 20):
            await self.rt.feed_audio(frame, self.ms)
            self.ms += 20

    async def start(self, key="user"):
        await self.event("input_audio_buffer.speech_started", item_id=key, audio_start_ms=self.ms)

    async def commit(self, key="user"):
        await self.frames(120, SILENCE)
        await self.event("input_audio_buffer.speech_stopped", item_id=key, audio_end_ms=self.ms)
        await self.event("input_audio_buffer.committed", item_id=key)

    async def transcript(self, text, key="user"):
        await self.event("conversation.item.input_audio_transcription.completed",
                         item_id=key, content_index=0, transcript=text)

    async def delta(self, audio, key="r"):
        await self.event("response.output_audio.delta", response_id=key, item_id="item-" + key,
                         content_index=0, output_index=0, delta=base64.b64encode(audio).decode())

    async def play(self, *, finished=False):
        await self.event("response.created", response={"id": "r", "status": "in_progress"})
        await self.delta(STRONG * 100)  # two seconds queued for telephony playout
        if finished:
            await self.event("response.output_audio.done", response_id="r", item_id="item-r")
            await self.event("response.done", response={"id": "r", "status": "completed"})
        await self.frames(200, SILENCE)


def test_prewarm_preserves_pcmu_and_adaptive_vad_and_short_standalone_reply(monkeypatch):
    async def run():
        async with Phone(monkeypatch) as p:
            audio = {}
            for update in p.commands("session.update"):
                for side, fields in update["session"].get("audio", {}).items():
                    audio.setdefault(side, {}).update(fields)
            assert audio["input"]["format"] == audio["output"]["format"] == {"type": "audio/pcmu"}
            assert audio["input"]["transcription"]["model"] == "gpt-transcribe"
            assert audio["input"]["turn_detection"] == VAD
            assert audio["output"]["voice"] == "cedar"
            await p.start()
            await p.frames(280)
            assert not p.commands("response.create")
            await p.commit()
            assert len(p.commands("response.create")) == 1
            await p.transcript("네.")
            assert len(p.commands("response.create")) == 1
            assert not p.commands("input_audio_buffer.commit")
            p.ms += 600
            await p.play()
            assert 700 <= p.rt.turn_metrics()["lastResponseMs"] <= 760
            assert p.rt.turn_metrics()["ignored"] == 0

    asyncio.run(run())


def test_legacy_still_clears_on_speech_started(monkeypatch):
    async def run():
        async with Phone(monkeypatch, adaptive=False) as p:
            await p.play()
            await p.start()
            p.call.clear_audio.assert_awaited_once()
            await p.frames(200)
            await p.commit()
            assert not p.commands("response.create")

    asyncio.run(run())


@pytest.mark.parametrize("text", ["예.", "그렇지.", "그래요.", "Yeah."])
def test_ack_during_queued_playback_never_clears_or_replies(monkeypatch, text):
    async def run():
        async with Phone(monkeypatch) as p:
            await p.play(finished=True)
            await p.start()
            await p.frames(340)
            await p.commit()
            await p.transcript(text)
            p.call.clear_audio.assert_not_awaited()
            assert not p.commands("response.cancel")
            assert not p.commands("conversation.item.truncate")
            assert not p.commands("response.create")
            assert p.rt.turn_metrics()["ignored"] == 1
            assert p.rt.turn_metrics()["interrupted"] == 0

    asyncio.run(run())


def test_short_question_after_generation_clears_queue_without_cancelling(monkeypatch):
    async def run():
        async with Phone(monkeypatch) as p:
            await p.play(finished=True)
            await p.start()
            await p.frames(380)
            await p.commit()
            p.call.clear_audio.assert_not_awaited()
            p.ms += 400  # ASR delay
            await p.transcript("그래요?")
            p.call.clear_audio.assert_awaited_once()
            assert not p.commands("response.cancel")
            assert len(p.commands("response.create")) == 1
            assert p.rt.turn_metrics()["interrupted"] == 1
            assert p.rt.turn_metrics()["ignored"] == 0

    asyncio.run(run())


@pytest.mark.parametrize("frame, threshold", [(STRONG, 460), (SOFT, 620)])
def test_sustained_interrupt_clears_once_and_rejects_late_chunks(monkeypatch, frame, threshold):
    async def run():
        async with Phone(monkeypatch) as p:
            await p.play()
            await p.start()
            await p.frames(threshold - 20, frame)
            p.call.clear_audio.assert_not_awaited()
            await p.frames(80, frame)
            p.call.clear_audio.assert_awaited_once()
            assert [m["response_id"] for m in p.commands("response.cancel")] == ["r"]
            truncate, = p.commands("conversation.item.truncate")
            assert truncate["item_id"] == "item-r" and truncate["content_index"] == 0
            assert 0 < truncate["audio_end_ms"] < 2000
            assert threshold - 20 <= p.rt.turn_metrics()["lastStopMs"] <= threshold + 60
            assert p.rt.turn_metrics()["interrupted"] == 1
            await p.delta(SOFT)
            assert p.call.send_audio.await_count == 100
            await p.event("response.done", response={"id": "r", "status": "cancelled"})
            await p.frames(380, SILENCE)  # Together with VAD padding the pause exceeds 480 ms.
            await p.commit()
            await p.transcript("다시 한 번만요.")
            assert len(p.commands("response.create")) == 1
            await p.event("response.created", response={"id": "next", "status": "in_progress"})
            await p.delta(STRONG, "next")
            await p.delta(SOFT)
            await p.event("response.output_audio.done", response_id="r", item_id="item-r")
            assert p.call.send_audio.await_count == 101
            p.call.send_audio.assert_awaited_with(STRONG)
            p.call.clear_audio.assert_awaited_once()

    asyncio.run(run())


def test_energy_without_vad_confirmation_does_not_clear_playback(monkeypatch):
    async def run():
        async with Phone(monkeypatch) as p:
            await p.play()
            await p.frames(780)
            p.call.clear_audio.assert_not_awaited()
            assert not p.commands("response.cancel")

    asyncio.run(run())


def test_early_commit_while_interrupting_leaves_room_for_continuation(monkeypatch):
    async def run():
        async with Phone(monkeypatch) as p:
            await p.play()
            await p.start()
            await p.frames(540)
            await p.event("response.done", response={"id": "r", "status": "cancelled"})
            await p.commit()
            await p.transcript("잠시만요.")
            await p.frames(100, SILENCE)
            assert not p.commands("response.create")
            await p.start("second")
            await p.frames(820)
            await p.frames(380, SILENCE)
            await p.commit("second")
            await p.transcript("다시 말씀해 주세요.", "second")
            assert len(p.commands("response.create")) == 1
            p.call.clear_audio.assert_awaited_once()

    asyncio.run(run())


def test_asr_timeout_replies_once_and_late_transcript_cannot_restart_turn(monkeypatch):
    async def run():
        async with Phone(monkeypatch) as p:
            await p.start()
            await p.frames(1100)
            await p.frames(120, SILENCE)
            await p.event("input_audio_buffer.speech_stopped", item_id="user", audio_end_ms=p.ms)
            p.ms += 1220  # Leave 30 ms on the 1.25 s ASR deadline.
            await p.event("input_audio_buffer.committed", item_id="user")
            assert not p.commands("response.create")
            await asyncio.wait_for(p.reply_sent.wait(), timeout=0.5)
            await p.transcript("지금 계세요?")
            assert len(p.commands("response.create")) == 1

    asyncio.run(run())


def test_incomplete_clause_waits_for_continuation_and_only_replies_once(monkeypatch):
    async def run():
        async with Phone(monkeypatch) as p:
            await p.start()
            await p.frames(1060)
            await p.commit()
            await p.transcript("제가 오늘은…")
            await p.frames(2180, SILENCE)
            assert not p.commands("response.create")
            await p.start("second")
            await p.transcript("늦게 도착했어요.", "user")
            assert not p.commands("response.create")
            await p.frames(940)
            await p.commit("second")
            await p.transcript("집에 있어요.", "second")
            assert len(p.commands("response.create")) == 1

    asyncio.run(run())


def test_stop_during_unfinished_clause_cancels_scheduled_reply(monkeypatch):
    async def run():
        async with Phone(monkeypatch) as p:
            await p.start()
            await p.frames(1100)
            await p.commit()
            await p.transcript("제가 오늘은…")
        assert not p.commands("response.create")

    asyncio.run(run())


def test_new_pcmu_before_late_server_start_defers_expiring_hold(monkeypatch):
    """A caller resumes at 2.29s but the next WS speech_started is still in flight."""
    async def run():
        async with Phone(monkeypatch) as p:
            await p.start()
            await p.frames(1040)
            await p.commit()
            await p.frames(2140, SILENCE)
            await p.frames(300)
            await p.transcript("제가 오늘은…")
            # Voice ended at 1020 ms. The clause deadline is now 20 ms away.
            await asyncio.sleep(0.06)
            assert not p.commands("response.create")
            await p.start("next")
            await p.frames(760)
            await p.commit("next")
            await p.transcript("친구를 만났어요.", "next")
            assert len(p.commands("response.create")) == 1
    asyncio.run(run())
