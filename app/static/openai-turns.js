// Server or semantic VAD handles normal turns. During WebRTC output even a speech_started
// event can clear playback, so commit overlapping speech manually instead.
const HOLD_MS = 2600;
const CONTINUOUS_MS = 620;
const STRONG_SPAN_MS = 460;
const STRONG_POWER = 0.001; // -30 dBFS. Quiet lead-ins and tails don't extend this span.
const TRANSCRIPT_TIMEOUT_MS = 1250;

export function isAcknowledgement(text) {
  // Keep questions, explicit requests, negatives and unknown utterances.
  if (/[?？]/u.test(text)) return false;
  const words = text.normalize("NFC").replace(/[\p{P}\s]/gu, "");
  return /^(?:네|넵|예|응|음|어|아|으응|맞아(?:요)?|그래(?:요)?|그렇지(?:요)?|그렇군요|그렇구나|그럼요|그쵸|그죠|아하|알겠어요){1,3}$/u.test(words);
}

export function seemsComplete(text) {
  return /(?:[요죠다네까군어지야래해임음]|[?？])(?:[.!,…\s]*)$/u.test(text.trim());
}

// Poll only energy, retaining neither microphone samples nor recordings.
export function monitorCall(stream, onLoud) {
  const ctx = new AudioContext({ sampleRate: 48000 });
  const mic = ctx.createMediaStreamSource(stream);
  const speaker = ctx.createGain();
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
      incoming.connect(speaker);
      return ctx.resume();
    },
    silence(muted) {
      const at = ctx.currentTime;
      speaker.gain.cancelScheduledValues(at);
      speaker.gain.setValueAtTime(speaker.gain.value, at);
      speaker.gain.linearRampToValueAtTime(muted ? 0 : 1, at + 0.005);
    },
    close() {
      clearInterval(timer);
      mic.disconnect();
      incoming?.disconnect();
      speaker.disconnect();
      void ctx.close().catch(() => {});
    },
  };
}

export function createTurnControl({ send, decision, begin, onIgnore, eagerness = "auto",
  quick = false, silence = () => {}, now = () => performance.now() }) {
  let generating, playing, turn, timer, first, last, quiet, greeting;
  let silencedId, strongStart, strongCount = 0;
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
  function commitOverlap() {
    if (closed || !turn?.local || turn.submitted) return;
    turn.submitted = true;
    turn.stopped = now();
    send({ type: "input_audio_buffer.commit" });
    if (!playing) setManual(false);
  }
  function cut() {
    if (!turn || turn.cut || !turn.overlap) return;
    turn.cut = true;
    if (!generating && !playing) return;
    if (quick) {
      silencedId = playing || generating;
      silence(true);
    }
    decision("interrupt");
    if (generating) {
      turn.cancelId = generating;
      send({ type: "response.cancel", response_id: generating });
    }
    if (playing) send({ type: "output_audio_buffer.clear" });
  }
  function loud(time, power = 0) {
    if (closed) return;
    if (last == null || time - last > 200) {
      first = time;
      strongStart = undefined;
      strongCount = 0;
    }
    last = time;
    if (!manual) return;
    if (quick && power >= STRONG_POWER) {
      strongStart ??= time;
      strongCount++;
    }
    if (!turn && time - first >= 80) {
      turn = { local: true, overlap: true, start: first };
    }
    if (!turn?.local || turn.submitted) return;
    const sustained = quick && power >= STRONG_POWER && strongCount >= 10
      && time - strongStart >= STRONG_SPAN_MS;
    if (sustained || time - turn.start >= CONTINUOUS_MS) cut();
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
      timer = setTimeout(respond, TRANSCRIPT_TIMEOUT_MS);
      return;
    }
    if (turn.overlap) {
      if (isAcknowledgement(turn.transcript) ||
          (quick && /^(?:(?:yeah|yes|uh-huh)[\s,.!]*){1,3}$/i.test(turn.transcript.trim()))) {
        decision("ignore");
        onIgnore(Boolean(playing));
        turn = null;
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
        // A cleared buffer may restart briefly. Never reopen for its stale audio.
        if (silencedId && generating !== silencedId) {
          silence(false);
          silencedId = null;
        }
        if (e.response.metadata?.purpose === "initial_greeting") greeting = generating;
        break;
      case "response.done":
        if (generating === e.response.id) generating = null;
        break;
      case "output_audio_buffer.started":
        playing = e.response_id;
        if (playing !== greeting && !turn) setManual(true);
        break;
      case "output_audio_buffer.cleared":
      case "output_audio_buffer.stopped":
        if (e.type === "output_audio_buffer.cleared" && turn?.cancelId && turn.cancelId === e.response_id) {
          turn.cleared = true;
        }
        if (!e.response_id || playing === e.response_id) {
          playing = null;
          if (!turn?.local || turn.submitted) setManual(false);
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
      return e.error?.code === "response_cancel_not_active" && Boolean(turn?.cleared) && !generating && !playing;
    },
    get pending() { return Boolean(turn); },
    close() { closed = true; cancelTimer(); clearTimeout(quiet); turn = null; },
  };
}
