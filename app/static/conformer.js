const STT_URL = "wss://op1-api.magovoice.com/stream_conformer/channeltalk";
const START = JSON.stringify({
  type: "start", encoding: "pcm_s16le", sample_rate: 16000, channels: 1, eou_silence_ms: 1500,
});

// Independent comparison captions only. Sohri owns the mic tracks and the conversation.
export function startConformer(stream, { onText, onStatus, onError }) {
  let context, source, encoder, socket, timer, resolveStop;
  let stopped = false;
  let stopping = false;
  let retries = 0;
  let confirmed = "";
  const done = new Promise((resolve) => { resolveStop = resolve; });

  function disconnectAudio() {
    source?.disconnect();
    if (encoder) {
      encoder.port.close();
      encoder.disconnect();
      encoder = null;
    }
  }

  function finish(error) {
    if (stopped) return;
    stopped = true;
    clearTimeout(timer);
    disconnectAudio();
    socket?.close();
    resolveStop(context?.close());
    if (error) {
      onText(confirmed);
      onError(error);
    } else {
      onStatus("인식 종료");
    }
  }

  function connect() {
    onStatus("연결 중");
    const ws = new WebSocket(STT_URL);
    socket = ws;
    const prefix = confirmed ? confirmed + " " : "";
    let error;
    timer = setTimeout(() => finish("Conformer 연결 시간이 초과됐습니다."), 10000);
    ws.onopen = () => {
      if (!stopped) ws.send(START);
    };
    ws.onmessage = ({ data }) => {
      if (stopped) return;
      try {
        const msg = JSON.parse(data);
        if (msg.type === "ready" && !encoder && !stopping) {
          clearTimeout(timer);
          encoder = new AudioWorkletNode(context, "conformer-pcm", {
            channelCount: 1, channelCountMode: "explicit",
          });
          encoder.port.onmessage = ({ data }) => {
            if (ws.readyState !== WebSocket.OPEN) return;
            if (data === "stop") {
              disconnectAudio();
              ws.send(JSON.stringify({ type: "stop" }));
            } else {
              ws.send(data);
            }
          };
          source.connect(encoder).connect(context.destination);
          onStatus("듣는 중");
        } else if (msg.type === "partial" || msg.type === "final") {
          // text is the whole connection's transcript, including the mutable last segment.
          const text = msg.text ? prefix + msg.text : prefix.trimEnd();
          if (msg.finalized || msg.type === "final") confirmed = text;
          onText(text);
          if (msg.type === "final") finish();
          else if (!stopping) onStatus(msg.finalized ? "문장 확정" : "인식 중");
        } else if (msg.type === "error") {
          // The following close code tells us whether to retry.
          error = `Conformer 오류 · ${msg.message}`;
        }
      } catch {
        finish("Conformer 음성 인식 데이터를 처리하지 못했습니다.");
      }
    };
    ws.onclose = ({ code }) => {
      if (stopped) return;
      if (code === 1013 && !stopping && retries < 3) {
        clearTimeout(timer);
        disconnectAudio();
        onText(confirmed);
        const seconds = 2 ** retries++;
        onStatus(`접속 한도 초과 · ${seconds}초 뒤 재시도`);
        timer = setTimeout(connect, seconds * 1000);
      } else {
        finish(error || `Conformer 연결이 종료됐습니다 (코드 ${code}).`);
      }
    };
  }

  async function start() {
    context = new AudioContext({ sampleRate: 16000 });
    timer = setTimeout(() => finish("Conformer 마이크 준비 시간이 초과됐습니다."), 10000);
    await Promise.all([
      context.resume(),
      context.audioWorklet.addModule(new URL("./conformer-worklet.js", import.meta.url)),
    ]);
    if (stopped) return;
    clearTimeout(timer);
    source = context.createMediaStreamSource(stream);
    connect();
  }
  start().catch(() => finish("Conformer를 시작할 수 없습니다. 브라우저와 오디오 설정을 확인해 주세요."));

  return {
    stop() {
      if (stopping || stopped) return done;
      stopping = true;
      if (encoder && socket.readyState === WebSocket.OPEN) {
        onStatus("마지막 문장 확인 중");
        encoder.port.postMessage("flush");
        timer = setTimeout(() => finish("Conformer 마지막 결과를 받지 못했습니다."), 3000);
      } else {
        finish();
      }
      return done;
    },
  };
}
