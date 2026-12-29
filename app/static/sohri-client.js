// The microphone track keeps streaming while the AI talks, so MAGO can hear the user
// cut in and stop the answer itself. Only the user's mute button changes the track.
const CONNECT_QUERY = {
  epd: "",
  conformer: "?speechInput=conformer",
  barge_in: "?speechInput=conformer&bargeInEnabled=true",
};

// session.created reports what the call really got. EPD calls omit both fields.
export function appliedInput(session) {
  if (session?.sohri?.speechInput !== "conformer") return "epd";
  return session.sohri.bargeInEnabled === true ? "barge_in" : "conformer";
}

export function buildSohriSession({ scenarioSlug, voicePreset, botFirst, minSpeech, endSilence, epdTimeout }) {
  if (![minSpeech, endSilence, epdTimeout].every(Number.isFinite)
      || minSpeech < 0.1 || minSpeech > 1800 || endSilence < 0.1 || endSilence > 5
      || epdTimeout < 0.1 || epdTimeout > 1800) {
    throw new Error("발화 감지 시간을 확인해 주세요. 최소 발화와 대기 시간은 0.1~1800초, 종료 무음은 0.1~5초입니다.");
  }
  if (minSpeech > epdTimeout) throw new Error("최소 발화 시간은 대기 시간보다 길 수 없습니다.");
  return {
    input_audio_transcription: { language: "ko" },
    sohri: { scenarioSlug, ...(voicePreset && { voicePreset }), botFirst, minSpeech, endSilence, epdTimeout },
  };
}

export function createSohriDialog({
  onInput, onSession, onState, onPartial, onTranscript, onCaption, onAudio, onInterrupted, onFailure, onEnd,
}) {
  let responseId = null;
  let startedAt = null;
  let initial = false;
  let ending = false;
  let timer;
  const captions = new Set();
  const finished = new Set();
  const searches = new Map();
  const segments = new Map();
  let searchTurn;

  function retireSearch() {
    if (searchTurn) searches.set(searchTurn, Infinity);
    searchTurn = null;
  }

  function resetResponse() {
    retireSearch();
    if (responseId) finished.add(responseId);
    clearTimeout(timer);
    responseId = null;
    startedAt = null;
    initial = false;
  }

  function finish(id) {
    if (id && id !== responseId) return;
    resetResponse();
    if (ending) onEnd("대화 완료");
    else onState("듣는 중", false);
  }

  // MAGO sends stream_aborted, response.done (cancelled) or both, in either order.
  // It may also abort after response.done (completed), while audio is still playing.
  function interrupt(id) {
    if (startedAt !== null) onInterrupted();
    onFailure("", "cancelled");
    finish(id);
  }

  function receive(event) {
    const id = event.response_id || event.response?.id;
    if (id && finished.has(id)) return;
    switch (event.type) {
      case "session.created":
        onInput(appliedInput(event.session));
        onSession(event.session);
        break;
      case "session.updated":
        onSession(event.session);
        break;
      case "sohri.input_audio_transcription.partial": {
        // Each partial is the whole utterance so far. Drop out-of-order ones,
        // including any that trail the final transcript.
        const { item_id: item, segment_index: segment = 0, transcript } = event;
        if (!item || !transcript?.trim() || segment < segments.get(item)) return;
        segments.set(item, segment);
        onPartial(transcript, item);
        break;
      }
      case "conversation.item.input_audio_transcription.completed": {
        if (!event.transcript?.trim()) return;
        const item = event.item_id ?? event.event_id;
        segments.set(item, Infinity);
        onTranscript(event.transcript, item);
        onState("응답 대기", true);
        break;
      }
      case "response.created":
        if (id === responseId) return;
        if (responseId) resetResponse();
        responseId = id;
        onState("생성 중", true, true);
        break;
      case "sohri.dialog_text":
      case "response.output_audio_transcript.done": {
        const text = event.text || event.transcript;
        if (captions.has(id) || !text?.trim()) return;
        retireSearch();
        captions.add(id);
        initial = event.is_initial === true;
        if (startedAt === null) onState("음성 준비 중", true, true);
        onCaption(text, event.turn_count);
        break;
      }
      case "sohri.tts_stream_start":
        if (startedAt !== null && id === responseId) return;
        if (responseId && responseId !== id) resetResponse();
        responseId = id;
        startedAt = performance.now();
        onAudio(id, initial);
        onState("AI 말하는 중", true, true);
        break;
      case "sohri.tts_stream_end": {
        // response.done and stream_end may both arrive seconds before playout ends.
        if (id !== responseId || startedAt === null || !Number.isFinite(event.duration_ms)) return;
        clearTimeout(timer);
        const remaining = startedAt + event.duration_ms - performance.now();
        if (remaining <= 0) finish(id);
        else timer = setTimeout(() => finish(id), remaining);
        break;
      }
      case "response.done":
        if (event.response?.status === "failed") {
          onFailure("Sohri가 응답을 만들지 못했습니다.", "failed");
          finish(id);
        } else if (event.response?.status === "cancelled") {
          interrupt(id);
        } else if (event.response?.status === "completed" && startedAt === null && !captions.has(id)) {
          // With botFirst=false the opening response is empty, with no TTS events.
          finish(id);
        }
        break;
      case "sohri.tts_stream_aborted":
        interrupt(id);
        break;
      case "sohri.dialog_complete":
        ending = true;
        if (!responseId) onEnd("대화 완료");
        break;
      case "sohri.web_search_status": {
        const { turnId, sequence, status, fallback } = event.data || {};
        if (!turnId || !Number.isFinite(sequence) || sequence <= searches.get(turnId)
            || startedAt !== null || captions.has(responseId)) return;
        if (searchTurn !== turnId) retireSearch();
        searchTurn = turnId;
        searches.set(turnId, sequence);
        if (status === "FAILED" && !fallback) {
          onFailure("웹 검색에 실패했습니다. 다시 말씀해 주세요.", "failed");
          finish(responseId);
        } else {
          onState(status === "SEARCHING" ? "검색 중" : "응답 대기", true, Boolean(responseId));
        }
        break;
      }
      case "error": {
        const { code, message } = event.error || {};
        onFailure(`Sohri (${code || "error"}) · ${message || "대화 중 오류가 발생했습니다."}`, "failed");
        if (code === "dm_scenario_error") onEnd("시나리오 설정 실패");
        else if (code === "tts_error" || (startedAt === null && code !== "conversation_already_has_active_response")) {
          finish(responseId);
        }
        break;
      }
    }
  }

  return { receive, dispose: () => clearTimeout(timer) };
}

function waitFor(target, event, ready, signal, timeout, message) {
  signal.throwIfAborted();
  if (ready()) return Promise.resolve();
  return new Promise((resolve, reject) => {
    function done(error) {
      clearTimeout(timer);
      target.removeEventListener(event, check);
      signal.removeEventListener("abort", abort);
      if (error) reject(error);
      else resolve();
    }
    const check = () => { if (ready()) done(); };
    const abort = () => done(signal.reason);
    const timer = setTimeout(() => done(message && new Error(message)), timeout);
    target.addEventListener(event, check);
    signal.addEventListener("abort", abort);
  });
}

export function createSohriSession(settings, callbacks, input = "epd") {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("마이크 사용을 위해 localhost 또는 HTTPS로 접속해 주세요.");
  const pc = new RTCPeerConnection({ iceServers: [{ urls: "stun:stun.l.google.com:19302" }] });
  const dc = pc.createDataChannel("oai-events");
  const audio = new Audio();
  audio.autoplay = true;
  const controller = new AbortController();
  const { signal } = controller;
  let mic;
  let comparison;
  const dialog = createSohriDialog({ ...callbacks, onEnd: disconnect });

  function end() {
    if (signal.aborted) return;
    controller.abort();
    dialog.dispose();
    dc.close();
    pc.close();
    audio.srcObject = null;
    const done = comparison?.stop();
    mic?.getTracks().forEach((track) => track.stop());
    return done;
  }

  function disconnect(reason) {
    if (signal.aborted) return;
    end();
    callbacks.onEnd(reason);
  }

  function send(event) {
    if (dc.readyState !== "open") throw new Error("Sohri 데이터 채널이 닫혔습니다.");
    dc.send(JSON.stringify(event));
  }

  pc.ontrack = ({ streams, track }) => {
    if (signal.aborted) return;
    audio.srcObject = streams[0] || new MediaStream([track]);
    audio.play().catch(() => {
      if (!signal.aborted) {
        callbacks.onFailure("브라우저의 음성 재생을 허용하고 다시 시작해 주세요.", "failed");
        disconnect("음성 재생 실패");
      }
    });
  };
  pc.onconnectionstatechange = () => {
    if (["failed", "disconnected", "closed"].includes(pc.connectionState)) disconnect("Sohri 연결 끊김");
  };
  dc.onclose = () => disconnect("Sohri 연결 종료");
  dc.onerror = () => disconnect("Sohri 데이터 채널 오류");
  dc.onmessage = ({ data }) => {
    if (signal.aborted) return;
    let event;
    try { event = JSON.parse(data); } catch { return; }
    if (event?.type) dialog.receive(event);
  };

  async function connect() {
    try {
      mic = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, autoGainControl: true },
      });
      if (signal.aborted) {
        mic.getTracks().forEach((track) => track.stop());
        signal.throwIfAborted();
      }
      pc.addTrack(mic.getAudioTracks()[0], mic);
      comparison = callbacks.onMic?.(mic);
      await pc.setLocalDescription(await pc.createOffer());
      // No trickle ICE. Some interfaces keep gathering after usable candidates
      // arrive, so use the guide's 3 s fallback and send the latest local SDP.
      await waitFor(pc, "icegatheringstatechange", () => pc.iceGatheringState === "complete", signal, 3000);
      const offer = pc.localDescription.sdp;
      if (!offer.includes("a=candidate:")) throw new Error("ICE 후보를 찾지 못했습니다. 네트워크를 확인해 주세요.");
      const response = await fetch(`/api/sohri/connect${CONNECT_QUERY[input]}`, {
        method: "POST", signal, headers: { "Content-Type": "application/sdp" }, body: offer,
      });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.detail || `Sohri 연결 실패 (HTTP ${response.status})`);
      }
      await pc.setRemoteDescription({ type: "answer", sdp: await response.text() });
      await waitFor(dc, "open", () => dc.readyState === "open", signal, 15000, "Sohri 연결 시간이 초과됐습니다.");
    } catch (error) {
      end();
      throw error;
    }
  }

  return {
    connect, end,
    greet() {
      send({ type: "session.update", session: settings });
      send({ type: "response.create" });
      if (settings.sohri.botFirst) callbacks.onState("첫 인사 준비 중", true);
    },
    setMuted(muted) { mic.getAudioTracks()[0].enabled = !muted; },
    cancel() { send({ type: "response.cancel" }); },
    sendText(text) {
      send({ type: "conversation.item.create", item: { content: [{ type: "input_text", text }] } });
      send({ type: "response.create" });
    },
  };
}
