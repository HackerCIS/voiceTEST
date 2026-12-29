// Server or semantic VAD handles normal turns. During WebRTC output even a speech_started
// event can clear playback, so commit overlapping speech manually instead.
const HOLD_MS = 2600;
const CONTINUOUS_MS = 620;
const STRONG_SPAN_MS = 460;
const STRONG_POWER = 0.001; // -30 dBFS. Quiet lead-ins and tails don't extend this span.
const TRANSCRIPT_TIMEOUT_MS = 1250;
const OVERLAP_TIMEOUT_MS = 2500; // The voice is already lowered or paused, so waiting is cheap.
// Quick mode yields in steps, because "그래요" and "잠깐만요" last equally long and only
// the transcript tells them apart. Lower the voice first, then pause it where it is.
// Both are undone for an acknowledgement. Longer speech is always a new turn.
const PAUSE_SPAN_MS = 760;
const PAUSE_MS = 900;
const CERTAIN_MS = 2000;
const MAX_LAG_MS = 10000;
const GAIN = { play: 1, soft: 0.35, pause: 0, stop: 0 };

export function isAcknowledgement(text) {
  // Keep questions, explicit requests, negatives and unknown utterances.
  const words = text.normalize("NFC").replace(/[\p{P}\s]/gu, "");
  // "그래요?" is mostly a reaction ("oh, really?"), unlike "네?" or "그렇지?".
  if (/[?？]/u.test(text)) return /^[아어오]?그래요?$/u.test(words);
  return /^(?:네|넵|예|응|음|흠|어|아|오|으응|맞아(?:요)?|맞네(?:요)?|맞습니다|그래(?:요)?|그렇지(?:요)?|그렇죠|그렇네(?:요)?|그렇군요|그렇구나|그렇습니다|그럼(?:요)?|그러게(?:요)?|그치(?:요)?|그쵸|그죠|아하|아이고|알겠어요|알겠습니다){1,4}$/u.test(words);
}

export function seemsComplete(text) {
  return /(?:[요죠다네까군어지야래해임음]|[?？])(?:[.!,…\s]*)$/u.test(text.trim());
}

// Poll only energy, retaining neither microphone samples nor recordings.
export function monitorCall(stream, onLoud) {
  const ctx = new AudioContext({ sampleRate: 48000 });
  const mic = ctx.createMediaStreamSource(stream);
  const speaker = ctx.createGain();
  // Raising the delay by the length of a pause resumes exactly where it began.
  const history = ctx.createDelay(MAX_LAG_MS / 1000);
  history.connect(speaker);
  speaker.connect(ctx.destination);
  let incoming;
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 1024;
  mic.connect(analyser);
  const buffer = new Float32Array(analyser.fftSize);
  const timer = setInterval(() => {
    if (ctx.state !== "running") return;
    analyser.getFloatTimeDomainData(buffer);
    let sum = 0;
    for (const v of buffer) sum += v * v;
    const power = sum / buffer.length;
    if (power > 0.0000631) onLoud(performance.now(), power); // -42 dBFS
  }, 20);
  void ctx.resume().catch(() => {});
  return {
    play(stream) {
      incoming?.disconnect();
      incoming = ctx.createMediaStreamSource(stream);
      incoming.connect(history);
      return ctx.resume();
    },
    output(gain, lagMs) {
      const at = ctx.currentTime;
      history.delayTime.setValueAtTime(lagMs / 1000, at);
      speaker.gain.cancelScheduledValues(at);
      speaker.gain.setValueAtTime(speaker.gain.value, at);
      speaker.gain.linearRampToValueAtTime(gain, at + 0.005);
    },
    close() {
      clearInterval(timer);
      mic.disconnect();
      incoming?.disconnect();
      history.disconnect();
      speaker.disconnect();
      void ctx.close().catch(() => {});
    },
  };
}

export function createTurnControl({ send, decision, begin, onIgnore, onEnded = () => {}, eagerness = "auto",
  quick = false, output = () => {}, now = () => performance.now() }) {
  let generating, playing, turn, timer, first, last, quiet, greeting;
  let strongStart, strongCount = 0;
  let voice = "play", voiceId, pausedAt, lag = 0, drainedAt, tail, cancelled;
  let detection = { type: "semantic_vad", eagerness, create_response: false, interrupt_response: false };
  let manual = false;
  let closed = false;
  const cancelTimer = () => { clearTimeout(timer); timer = null; };
  function setManual(value) {
    if (manual === value) return;
    manual = value;
    first = last = undefined;
    strongStart = undefined;
    strongCount = 0;
    const turn_detection = value ? null : detection;
    send({ type: "session.update", session: { type: "realtime", audio: { input: { turn_detection } } } });
    if (value) send({ type: "input_audio_buffer.clear" });
  }
  function setVoice(next) {
    if (voice === next) return;
    if (next === "pause") pausedAt = now();
    if (voice === "pause" && next === "play") lag = Math.min(lag + now() - pausedAt, MAX_LAG_MS);
    voice = next;
    output(GAIN[voice], lag);
    if (voice === "play") finishTail();
  }
  function resetVoice() {
    if (voice === "play" && !lag) return;
    voice = "play";
    lag = 0;
    output(GAIN.play, 0);
  }
  function ended() {
    const trailing = drainedAt != null && playing;
    clearTimeout(tail);
    drainedAt = null;
    playing = null;
    if (!turn?.local || turn.submitted) setManual(false);
    if (trailing) onEnded(trailing);
  }
  // The server stops counting playback before a resumed voice has caught up.
  function finishTail() {
    clearTimeout(tail);
    if (drainedAt != null && voice !== "pause") tail = setTimeout(ended, Math.max(0, drainedAt + lag - now()));
  }
  function commitOverlap() {
    if (closed || !turn?.local || turn.submitted) return;
    turn.submitted = true;
    turn.stopped = now();
    send({ type: "input_audio_buffer.commit" });
    if (!playing) setManual(false);
  }
  function cut() {
    if (!turn || turn.cut) return;
    turn.cut = true;
    // Also covers speech that resumed just before its early reply was created.
    if (!generating && !playing) return;
    if (quick) {
      voiceId = playing || generating;
      setVoice("stop");
    }
    decision("interrupt");
    if (generating) {
      cancelled = { id: generating, cleared: !playing };
      send({ type: "response.cancel", response_id: generating });
    }
    if (drainedAt != null) ended();
    else if (playing) send({ type: "output_audio_buffer.clear" });
  }
  function yieldVoice(time, power) {
    if (turn.cut || (!generating && !playing)) return;
    const span = power >= STRONG_POWER && strongCount >= 10 ? time - strongStart : 0;
    const elapsed = time - turn.start;
    if (turn.voiced >= CERTAIN_MS) cut();
    else if (voice !== "pause" && (span >= PAUSE_SPAN_MS || elapsed >= PAUSE_MS)) {
      setVoice("pause");
      decision("pause");
    } else if (voice === "play" && (span >= STRONG_SPAN_MS || elapsed >= CONTINUOUS_MS)) {
      setVoice("soft");
      decision("soften");
    }
  }
  function loud(time, power = 0) {
    if (closed) return;
    if (last == null || time - last > 200) {
      first = time;
      strongStart = undefined;
      strongCount = 0;
    }
    const step = last == null ? 0 : time - last;
    last = time;
    if (!manual) return;
    if (quick && power >= STRONG_POWER) {
      strongStart ??= time;
      strongCount++;
    }
    if (!turn && time - first >= 80) {
      turn = { local: true, overlap: true, start: first, voiced: time - first };
    } else if (turn?.local && step <= 100) {
      turn.voiced += step;
    }
    if (!turn?.local || turn.submitted) return;
    if (quick) yieldVoice(time, power);
    else if (time - turn.start >= CONTINUOUS_MS) cut();
    clearTimeout(quiet);
    quiet = setTimeout(commitOverlap, 480);
  }
  function respond() {
    cancelTimer();
    if (closed || !turn) return;
    cut();
    begin(turn.id, turn.stopped);
    turn = null;
    decision("respond");
    send({ type: "response.create" });
  }
  function decide() {
    if (!turn?.committed) return;
    cancelTimer();
    // A resumed speaker already completed both parts. Normal brief answers
    // outside AI playback, including "네", always get a response.
    if (turn.cut || turn.resumed || (!turn.overlap && turn.duration < 700)) return respond();
    if (turn.transcript == null) {
      timer = setTimeout(respond, quick && turn.overlap ? OVERLAP_TIMEOUT_MS : TRANSCRIPT_TIMEOUT_MS);
      return;
    }
    if (turn.overlap) {
      // A cough or a door leaves no words. Don't drop the answer unless it went on.
      const noise = quick && voice !== "pause" && !/[\p{L}\p{N}]/u.test(turn.transcript);
      if (noise || isAcknowledgement(turn.transcript) ||
          (quick && /^(?:(?:yeah|yes|uh-huh)[\s,.!]*){1,3}$/i.test(turn.transcript.trim()))) {
        const { stopped } = turn;
        turn = null;
        setVoice("play");
        decision("ignore");
        onIgnore(Boolean(playing));
        // Judge words that began and ended while this transcript was on its way.
        if (manual && first >= stopped && last - first >= 80) {
          turn = { local: true, overlap: true, start: first, voiced: last - first };
          clearTimeout(quiet);
          quiet = setTimeout(commitOverlap, Math.max(0, last + 480 - now()));
        }
        return;
      }
      return respond();
    }
    // Leave additional room after an unfinished Korean clause. New speech
    // supersedes the pending reply while both inputs remain in conversation.
    const remaining = turn.lastVoice + HOLD_MS - now();
    if (remaining > 0 && !seemsComplete(turn.transcript)) {
      decision("wait");
      timer = setTimeout(respond, remaining);
    } else respond();
  }
  function event(e) {
    if (closed) return;
    const id = e.item_id;
    switch (e.type) {
      case "session.created": {
        // On return from manual overlap handling, restore the VAD used at
        // connection time, including server-side silence and padding values.
        const vad = e.session?.audio?.input?.turn_detection;
        if (vad?.type === "server_vad") {
          detection = {
            type: vad.type, threshold: vad.threshold, prefix_padding_ms: vad.prefix_padding_ms,
            silence_duration_ms: vad.silence_duration_ms, create_response: false, interrupt_response: false,
          };
        }
        break;
      }
      case "response.created":
        generating = e.response.id;
        if (e.response.metadata?.purpose === "initial_greeting") greeting = generating;
        break;
      case "response.done":
        if (generating === e.response.id) generating = null;
        break;
      case "output_audio_buffer.started":
        // The stopped answer can still trickle in, or restart briefly after a clear,
        // even once the next response exists. Reopen only when the next one plays.
        if (e.response_id !== voiceId) resetVoice();
        voiceId = playing = e.response_id;
        clearTimeout(tail);
        drainedAt = null;
        if (playing !== greeting && !turn) setManual(true);
        break;
      case "output_audio_buffer.cleared":
      case "output_audio_buffer.stopped":
        if (e.type === "output_audio_buffer.cleared" && cancelled?.id === e.response_id) cancelled.cleared = true;
        if (!e.response_id || playing === e.response_id) {
          if (e.type === "output_audio_buffer.stopped" && (lag || voice === "pause")) {
            drainedAt = now();
            finishTail();
          } else ended();
        }
        break;
      case "input_audio_buffer.speech_started": {
        const resumed = Boolean(turn);
        cancelTimer();
        turn = { id, start: now(), overlap: Boolean(playing || generating), resumed };
        if (resumed) decision("resume");
        break;
      }
      case "input_audio_buffer.speech_stopped":
        if (turn && turn.id === id) turn.stopped = now();
        break;
      case "input_audio_buffer.committed":
        if (turn?.local && turn.submitted && !turn.id) turn.id = id;
        if (!turn || turn.id !== id || turn.committed) return;
        turn.committed = true;
        turn.stopped ??= now();
        turn.lastVoice = last != null && last > turn.start - 380 ? last : turn.stopped;
        turn.duration = turn.lastVoice - turn.start + 250;
        decide();
        break;
      case "conversation.item.input_audio_transcription.completed":
      case "conversation.item.input_audio_transcription.failed":
        if (turn && turn.id === id) {
          turn.transcript = e.transcript || "";
          decide();
        }
        break;
    }
  }
  return {
    event, loud,
    isSettledCancellation(e) {
      const settled = e.error?.code === "response_cancel_not_active" && Boolean(cancelled?.cleared)
        && generating !== cancelled.id && playing !== cancelled.id;
      if (settled) cancelled = null; // One cancellation explains one error.
      return settled;
    },
    // The server finished, but a resumed voice is still catching up.
    get trailing() { return drainedAt != null; },
    get pending() { return Boolean(turn); },
    close() { closed = true; cancelTimer(); clearTimeout(quiet); clearTimeout(tail); turn = null; },
  };
}
