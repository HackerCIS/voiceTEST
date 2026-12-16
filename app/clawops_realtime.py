"""ClawOps 0.56 Realtime fixes and content-free phone timing logs.

The SDK exposes no Realtime event callback, so this small subclass uses its
_handle_event / _cleanup hooks. Keep compatibility tests with the optional SDK.
Audio remains PCMU; ClawOps continues to own playback pacing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any

from clawops.agent import OpenAIRealtime

from app.phone_turns import PhoneTurn, VoiceActivity
from app.turn_config import short_silence_vad

# Uvicorn configures this logger; plain CLI runs inherit basicConfig instead.
logger = logging.getLogger("uvicorn.error.phone")


class PhoneOpenAIRealtime(OpenAIRealtime):
    def __init__(self, *, adaptive: bool = False, transcription_model: str = "gpt-transcribe",
                 **kwargs: Any) -> None:
        if adaptive:
            kwargs["turn_detection"] = short_silence_vad()
        super().__init__(**kwargs)
        self._adaptive = adaptive
        self._transcription_model = transcription_model
        # The call's input stream and the OpenAI event loop run independently.
        # A clear must not race with sending the rest of an old audio delta.
        self._turn_lock = asyncio.Lock()
        self._deadline: asyncio.Task[None] | None = None
        self._cancelled_responses: deque[str] = deque(maxlen=32)
        self._interrupted_items: deque[str] = deque(maxlen=32)
        self._reset_diagnostics()

    def _reset_diagnostics(self) -> None:
        self._speech_stopped_at: float | None = None
        self._last_input_at: float | None = None
        self._last_delta_at: float | None = None
        self._max_input_gap_ms = 0.0
        self._max_input_send_ms = 0.0
        self._max_delta_gap_ms = 0.0
        self._response_audio_bytes = 0
        self._interruptions = 0
        self._dropped_audio_chunks = 0
        self._stop_logged = False
        self._turn: PhoneTurn | None = None
        self._voice = VoiceActivity()
        self._generating: str | None = None
        self._cancelled_responses.clear()
        self._reply_origin: float | None = None
        self._ignored = 0
        self._last_response_ms: int | None = None
        self._last_stop_ms: int | None = None
        self._audio_content_index = 0
        self._first_media_frame = True

    def turn_metrics(self) -> dict[str, int | None]:
        return {"lastResponseMs": self._last_response_ms, "lastStopMs": self._last_stop_ms,
                "ignored": self._ignored, "interrupted": self._interruptions}

    def _log_timing(self, phase: str, **values: Any) -> None:
        # Never log phone numbers, transcripts, instructions, audio, or API keys.
        logger.info("[PHONE-RT] %s", json.dumps({
            "phase": phase,
            "callId": getattr(self._call, "call_id", "prewarm"),
            **values,
        }, ensure_ascii=False))

    async def prewarm(self) -> None:
        # start() can retry after a failed prewarm, or reuse an inbound session.
        if self._connection is not None or self._client is not None or self._tasks:
            await self.stop()
        self._interrupted_items.clear()
        self._playback = None
        self._reset_diagnostics()
        started = time.monotonic()
        try:
            await super().prewarm()
            if self._adaptive:
                # SDK 0.56 hardcodes its ASR model. Override before attaching
                # any inbound media, keeping the SDK's PCMU setup and greeting.
                await self._connection.session.update(session={
                    "type": "realtime",
                    "audio": {"input": {"transcription": {
                        "model": self._transcription_model, "language": self._config.language,
                    }}},
                })
        except BaseException:
            await self.stop()
            raise
        self._log_timing("openai_ready", elapsedMs=round((time.monotonic() - started) * 1000))

    async def attach(self, call: Any) -> None:
        await super().attach(call)
        self._log_timing("attached", direction=call.direction)

    async def feed_audio(self, audio: bytes, timestamp: int) -> None:
        started = time.monotonic()
        if self._last_input_at is not None:
            self._max_input_gap_ms = max(self._max_input_gap_ms, (started - self._last_input_at) * 1000)
        self._last_input_at = started
        if self._adaptive and self._connection:
            async with self._turn_lock:
                if self._first_media_frame and self._playback:
                    self._playback.start_ts = timestamp
                self._first_media_frame = False
                self._latest_media_ts = timestamp
                sustained = self._voice.observe(audio, timestamp, started)
                turn = self._turn
                if sustained and turn and turn.overlap and not turn.cut and turn.stopped is None:
                    await self._interrupt(turn)
        await super().feed_audio(audio, timestamp)
        self._max_input_send_ms = max(self._max_input_send_ms, (time.monotonic() - started) * 1000)

    def _playing(self) -> bool:
        pb = self._playback
        return bool(self._generating or (pb and (pb.generating or
                    pb.elapsed_ms(self._latest_media_ts) < pb.total_audio_ms)))

    async def _interrupt(self, turn: PhoneTurn) -> None:
        turn.cut = True
        if not self._connection or not self._playing():
            return
        pb, generating = self._playback, self._generating
        if generating:
            self._cancelled_responses.append(generating)
        if pb and pb.item_id:
            self._interrupted_items.append(pb.item_id)
        self._interruptions += 1
        onset = turn.onset if turn.onset is not None else turn.started
        elapsed = round((time.monotonic() - onset) * 1000)
        self._last_stop_ms = max(elapsed, self._voice.span_ms())
        # Clear the actual phone queue first. The WS transport has no WebRTC
        # output buffer. The SDK also cancels any pending tool tasks here.
        await self._handle_truncation()
        if generating:
            await self._connection.response.cancel(response_id=generating)
            self._generating = None
        if pb and pb.item_id:
            played = min(pb.elapsed_ms(self._latest_media_ts), pb.total_audio_ms,
                         self._response_audio_bytes // 8)
            if played < self._response_audio_bytes // 8:
                await self._connection.conversation.item.truncate(
                    item_id=pb.item_id, content_index=self._audio_content_index, audio_end_ms=played)
        self._log_timing("interrupt", stopRequestMs=self._last_stop_ms)

    def _cancel_deadline(self) -> None:
        task, self._deadline = self._deadline, None
        if task and task is not asyncio.current_task():
            task.cancel()

    async def _delayed_reply(self, turn: PhoneTurn, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            async with self._turn_lock:
                if self._turn is turn and self._connection and self._deadline is asyncio.current_task():
                    await self._respond(turn)
        except Exception as error:
            self._log_timing("reply_error", errorType=type(error).__name__)

    async def _respond(self, turn: PhoneTurn) -> None:
        self._cancel_deadline()
        if not self._connection or self._turn is not turn:
            return
        # A caller can already be speaking again while speech_started is in
        # flight. Give that event one bounded chance to cancel the pending reply.
        last = self._voice.last_at
        if (not turn.waited_for_vad and turn.stopped is not None and last is not None
                and last > turn.stopped and time.monotonic() - last < 0.6):
            turn.waited_for_vad = True
            self._deadline = asyncio.create_task(self._delayed_reply(turn, 0.7))
            return
        if turn.overlap and not turn.cut:
            await self._interrupt(turn)
        self._turn = None
        self._speech_stopped_at = turn.stopped
        self._reply_origin = turn.last_voice
        await self._connection.response.create()

    async def _decide(self, turn: PhoneTurn) -> None:
        if not turn.committed:
            return
        self._cancel_deadline()
        now = time.monotonic()
        action, delay = turn.decision(now)
        if action == "ignore":
            self._turn = None
            self._ignored += 1
            self._log_timing("ignore", ignored=self._ignored)
            return
        # While the agent is talking, give an overlapping request the same
        # 480 ms end-of-speech margin as mode 02's manual commit.
        if turn.overlap and turn.last_voice is not None:
            delay = max(delay, turn.last_voice + 0.48 - now)
        if delay > 0:
            self._deadline = asyncio.create_task(self._delayed_reply(turn, delay))
        else:
            await self._respond(turn)

    async def _adaptive_event(self, event: Any, now: float) -> bool:
        """Return True when the SDK's automatic handling must be bypassed."""
        kind = event.type
        item_id = getattr(event, "item_id", None)
        turn = self._turn
        if kind == "response.created":
            self._generating = event.response.id
        elif kind == "response.done":
            if self._generating == event.response.id:
                self._generating = None
        elif kind == "input_audio_buffer.speech_started":
            self._cancel_deadline()
            self._turn = PhoneTurn(
                item_id, now, self._playing(), resumed=bool(turn), cut=bool(turn and turn.cut),
                audio_start_ms=getattr(event, "audio_start_ms", None),
            )
            if self._voice.last_at is not None and now - self._voice.last_at < 0.55:
                self._turn.onset = self._voice.last_at - self._voice.span_ms() / 1000
            self._log_timing("speech_started", overlap=self._turn.overlap, resumed=self._turn.resumed)
            # SDK 0.56 clears audio here even if interrupt_response is False.
            return True
        elif kind in ("input_audio_buffer.speech_stopped", "input_audio_buffer.committed"):
            if turn and item_id == turn.item_id and not turn.committed:
                if turn.stopped is None:
                    turn.stopped = now
                    last = self._voice.last_at
                    turn.last_voice = last if last is not None and last >= turn.started - 0.38 else now
                    end = getattr(event, "audio_end_ms", None)
                    if end is not None and turn.audio_start_ms is not None:
                        vad = self._config.turn_detection
                        duration = end - turn.audio_start_ms - vad["silence_duration_ms"]
                        if turn.audio_start_ms > 0:
                            duration -= vad["prefix_padding_ms"]
                        turn.duration_ms = max(0, duration)
                    self._log_timing("speech_stopped")
                if kind == "input_audio_buffer.committed":
                    turn.committed = True
                    await self._decide(turn)
            return True
        elif kind in ("conversation.item.input_audio_transcription.completed",
                      "conversation.item.input_audio_transcription.failed"):
            if turn and turn.item_id == item_id:
                turn.transcript = getattr(event, "transcript", None) or ""
                await self._decide(turn)
            # No transcript is needed by the phone UI or SDK debug logger.
            return True
        elif kind == "response.output_audio_transcript.done":
            return True
        elif kind == "error":
            code = getattr(event.error, "code", None)
            self._log_timing("realtime_error", code=code)
            return True
        return False

    async def _handle_event(self, event: Any) -> None:
        if not self._adaptive:
            await self._process_event(event)
            return
        async with self._turn_lock:
            if not await self._adaptive_event(event, time.monotonic()):
                await self._process_event(event)

    async def _process_event(self, event: Any) -> None:
        event_type = event.type
        now = time.monotonic()
        item_id = getattr(event, "item_id", None)

        if event_type in {"response.output_audio.delta", "response.output_audio.done"}:
            # An interrupted response can still have deltas in flight. The SDK
            # otherwise recreates playback after clear_audio() and replays them.
            if ((item_id and item_id in self._interrupted_items)
                    or getattr(event, "response_id", None) in self._cancelled_responses):
                if event_type.endswith(".delta"):
                    self._dropped_audio_chunks += 1
                return

        if event_type == "input_audio_buffer.speech_started":
            if self._playback and self._playback.item_id:
                self._interrupted_items.append(self._playback.item_id)
                if self._playback.generating or self._playback.elapsed_ms(self._latest_media_ts) < self._playback.total_audio_ms:
                    self._interruptions += 1
            self._speech_stopped_at = None
            self._log_timing("speech_started", interruptions=self._interruptions)
        elif event_type == "input_audio_buffer.speech_stopped":
            self._speech_stopped_at = now
            self._log_timing("speech_stopped")
        elif event_type == "response.created":
            self._last_delta_at = None
            self._max_delta_gap_ms = 0.0
            self._response_audio_bytes = 0
        elif event_type == "response.output_audio.delta":
            # A tool continuation/new response may arrive without speech_started.
            # Do not inherit a completed response's remainder/generating state.
            if self._playback and item_id and item_id != self._playback.item_id:
                self._playback = None
            self._audio_content_index = getattr(event, "content_index", 0)
            if self._last_delta_at is None:
                if self._reply_origin is not None:
                    self._last_response_ms = round((now - self._reply_origin) * 1000)
                    self._reply_origin = None
                delay = (now - self._speech_stopped_at) * 1000 if self._speech_stopped_at is not None else None
                self._log_timing("first_audio", speechStopToAudioMs=round(delay) if delay is not None else None,
                                 voiceEndToAudioMs=self._last_response_ms)
                self._speech_stopped_at = None
            else:
                self._max_delta_gap_ms = max(self._max_delta_gap_ms, (now - self._last_delta_at) * 1000)
            self._last_delta_at = now
            padding = len(event.delta) - len(event.delta.rstrip("="))
            self._response_audio_bytes += len(event.delta) * 3 // 4 - padding
        elif event_type == "response.done":
            self._log_timing(
                "response_done",
                status=event.response.status,
                generatedAudioMs=round(self._response_audio_bytes / 8),
                maxDeltaGapMs=round(self._max_delta_gap_ms),
                maxInputGapMs=round(self._max_input_gap_ms),
                maxInputSendMs=round(self._max_input_send_ms),
                droppedAudioChunks=self._dropped_audio_chunks,
            )
        await super()._handle_event(event)

    async def _close_resources(self) -> None:
        # stop() and the receive-loop finally block can run concurrently. Detach
        # first so they never both close the same WebSocket, and also release
        # the SDK's HTTP client. A slow peer can still hit the close timeout.
        self._cancel_deadline()
        self._turn = None
        connection, self._connection = self._connection, None
        client, self._client = self._client, None
        try:
            if connection is not None:
                try:
                    await asyncio.wait_for(connection.close(), timeout=2.0)
                except Exception as error:
                    self._log_timing("close_error", errorType=type(error).__name__)
        finally:
            if client is not None:
                await client.close()

    async def _cleanup(self) -> None:
        try:
            await self._close_resources()
        finally:
            self._close_llm_span()

    async def stop(self) -> None:
        try:
            await self._close_resources()
        finally:
            await super().stop()
        if not self._stop_logged:
            self._stop_logged = True
            self._log_timing("stopped", interruptions=self._interruptions, droppedAudioChunks=self._dropped_audio_chunks)
