import { formatDuration } from "./latency.js?v=20261215-sohri";
import { createLatencyDashboard } from "./latency-ui.js?v=20261215-sohri";
import { createPhoneSession, normalizePhoneNumber, phoneStatusLabel } from "./phone-client.js?v=20260917-2";
import { connectLivekitTranscript } from "./livekit-transcript.js?v=20261008-transcript";
import { decodeBase64, playPcmBytes } from "./v4-client.js?v=20261030-v4pipe";
import { createSohriSession } from "./sohri-client.js?v=20261229-bargein";
import { createTurnControl, monitorCall } from "./openai-turns.js?v=20261229-backchannel";
import {
  clearConformer, compareConformer, loadSohriOptions, readSohriInput, readSohriSettings, showSohriInput, showSohriSettings,
} from "./sohri-ui.js?v=20261229-bargein";

const MODE_INFO = {
  elevenlabs: {
    number: "01",
    label: "ElevenLabs",
    provider: "ElevenLabs Agent",
    fallbackModel: "Agent 설정 모델",
    description: "ElevenLabs 에이전트가 듣고, 답하고, 말합니다. 답은 그 에이전트에 설정된 LLM이 씁니다.",
  },
  openai_realtime: {
    number: "02",
    label: "OpenAI Realtime",
    provider: "OpenAI Realtime",
    fallbackModel: "gpt-realtime-2.1",
    description: "음성을 직접 듣고 말합니다. 맞장구 구분을 켜면 음량과 전사도 함께 사용합니다.",
  },
  hybrid: {
    number: "03",
    label: "ElevenLabs + OpenAI",
    provider: "ElevenLabs Agent + OpenAI LLM",
    fallbackModel: "gpt-5.4",
    description: "01과 같이 ElevenLabs 에이전트가 듣고 말합니다. 답 문장만 OpenAI gpt-5.4가 씁니다. 오디오 태그는 없습니다.",
  },
  clawops: {
    number: "04",
    label: "ClawOps Phone",
    supportsLatency: false,
    provider: "ClawOps Phone",
    fallbackModel: "gpt-realtime-2.1 · 070",
    description: "070 전화로 OpenAI Realtime과 대화합니다. 수신과 발신 모두 전화 턴 감지 방식을 고를 수 있습니다.",
  },
  livekit_phone: {
    number: "05",
    label: "LiveKit Phone",
    supportsLatency: false,
    provider: "LiveKit · ClawOps SIP",
    fallbackModel: "gpt-realtime-2.1",
    description: "070 전화를 LiveKit 방에 붙입니다. 상담은 gpt-realtime-2.1이 합니다.",
  },
  gpt_live_phone: {
    number: "06",
    label: "GPT-Live Phone",
    supportsLatency: false,
    provider: "LiveKit · GPT-Live",
    fallbackModel: "gpt-live-1 · gpt-5.6-luna",
    description: "05와 같은 전화입니다. 말은 gpt-live가 하고, 판단은 뒤의 모델이 합니다.",
  },
  v4_turbo: {
    number: "07",
    label: "v4 Turbo",
    provider: "ElevenLabs v4 Turbo + OpenAI",
    fallbackModel: "v4 Turbo · gpt-5.4",
    description: "ElevenLabs가 듣고, OpenAI가 오디오 태그가 들어간 답을 쓰고, Eleven v4 Turbo가 그 답을 읽습니다. 프롬프트는 app/prompts/v4_turbo.txt 입니다.",
  },
  v4: {
    number: "08",
    label: "v4",
    provider: "ElevenLabs v4 + OpenAI",
    fallbackModel: "v4 · gpt-5.4",
    description: "07과 같은 듣고 답하는 구조입니다. 목소리만 Eleven v4입니다. 프롬프트와 목소리 ID는 07과 같습니다.",
  },
  sohri: {
    number: "09",
    label: "MAGO Sohri",
    provider: "MAGO · WebRTC",
    fallbackModel: "Sohri Realtime",
    description: "MAGO 시나리오로 대화합니다. 끼어들기를 켜면 AI가 말하는 중에도 듣습니다. 음성 응답 시간은 전사 수신부터 측정합니다.",
  },
};

const LIVEKIT_MODES = new Set(["livekit_phone", "gpt_live_phone"]);

function isLivekitMode(mode = selectedMode) {
  return LIVEKIT_MODES.has(mode);
}

function livekitHealth(mode = selectedMode) {
  return healthData?.modes?.[mode] || {};
}

function livekitApiPrefix(mode = selectedMode) {
  return mode === "gpt_live_phone" ? "/api/gpt-live-phone" : "/api/livekit-phone";
}

const elements = {
  modeButtons: [...document.querySelectorAll(".mode-button")],
  providerLabel: document.querySelector("#provider-label"),
  modelLabel: document.querySelector("#model-label"),
  modeDescription: document.querySelector("#mode-description"),
  start: document.querySelector("#start-button"),
  stop: document.querySelector("#stop-button"),
  mute: document.querySelector("#mute-button"),
  clear: document.querySelector("#clear-button"),
  statusDot: document.querySelector("#status-dot"),
  statusText: document.querySelector("#status-text"),
  sessionId: document.querySelector("#session-id"),
  modeBadge: document.querySelector("#mode-badge"),
  error: document.querySelector("#error-message"),
  transcript: document.querySelector("#transcript"),
  messageForm: document.querySelector("#message-form"),
  messageInput: document.querySelector("#message-input"),
  send: document.querySelector("#send-button"),
  connectMetric: document.querySelector("#connect-metric"),
  turnMetric: document.querySelector("#turn-metric"),
  tokenMetric: document.querySelector("#token-metric"),
  sessionPanel: document.querySelector(".session-panel"),
  metricsPanel: document.querySelector(".metrics"),
  phoneSettings: document.querySelector("#phone-settings"),
  phoneDirections: [...document.querySelectorAll('[name="phone-direction"]')],
  phoneDestination: document.querySelector("#phone-destination"),
  phoneNumber: document.querySelector("#phone-to-number"),
  phoneFromNumber: document.querySelector("#phone-from-number"),
  phoneHelp: document.querySelector("#phone-help"),
  phoneProfile: document.querySelector("#phone-profile"),
  phoneProfileHint: document.querySelector("#phone-profile-hint"),
  livePanel: document.querySelector("#live-panel"),
  phoneMetrics: document.querySelector("#phone-metrics"),
  phoneResponse: document.querySelector("#phone-response"),
  phoneStop: document.querySelector("#phone-stop"),
  phoneIgnored: document.querySelector("#phone-ignored"),
  phoneInterrupted: document.querySelector("#phone-interrupted"),
  livekitSettings: document.querySelector("#livekit-settings"),
  livekitDirections: [...document.querySelectorAll('[name="livekit-direction"]')],
  livekitDestination: document.querySelector("#livekit-destination"),
  livekitNumber: document.querySelector("#livekit-to-number"),
  livekitFromNumber: document.querySelector("#livekit-from-number"),
  livekitSipUri: document.querySelector("#livekit-sip-uri"),
  livekitAgentName: document.querySelector("#livekit-agent-name"),
  livekitLegend: document.querySelector("#livekit-legend"),
  livekitChecklist: document.querySelector("#livekit-checklist"),
  livekitHelp: document.querySelector("#livekit-help"),
  sohriSettings: document.querySelector("#sohri-settings"),
  sohriInput: document.querySelector("#sohri-input"),
  openaiSettings: document.querySelector("#openai-settings"),
  profile: document.querySelector("#openai-profile"),
  quick: document.querySelector("#openai-quick"),
  profileHint: document.querySelector("#openai-hint"),
  sohriCancel: document.querySelector("#sohri-cancel"),
  tokenLabel: document.querySelector("#token-label"),
};

const linkedMode = location.hash.slice(1);
let selectedMode = Object.hasOwn(MODE_INFO, linkedMode) ? linkedMode : "elevenlabs";
let activeSession = null;
let currentRunId = null;
let isConnecting = false;
let uiConnected = false;
let isMuted = false;
let healthData = null;
let isAssistantSpeaking = false;
let loadingSohriOptions = false;
let phoneDirection = "inbound";
let livekitDirection = "inbound";

const metrics = {
  startedAt: 0,
  turns: 0,
  tokens: 0,
};

const dashboard = createLatencyDashboard({
  modeInfo: MODE_INFO,
  getModel: measuredModel,
  onChange: updateControls,
});

function resetMetrics() {
  metrics.startedAt = 0;
  metrics.turns = 0;
  metrics.tokens = 0;
  elements.connectMetric.textContent = "—";
  elements.turnMetric.textContent = "0";
  elements.tokenMetric.textContent = "—";
  renderPhoneMetrics();
}

function beginMetrics() {
  resetMetrics();
  metrics.startedAt = performance.now();
}

function markConnectedMetric() {
  if (metrics.startedAt) {
    elements.connectMetric.textContent = formatDuration(
      performance.now() - metrics.startedAt,
    );
  }
}

function noteUserTurn(kind, startSource, { key, at } = {}) {
  const turn = dashboard.tracker.start({ kind, startSource, key, at });
  if (!turn) return null;
  metrics.turns = dashboard.tracker.turns;
  elements.turnMetric.textContent = String(metrics.turns);
  dashboard.selectInput(kind);
  updateControls();
  return turn;
}

function noteAssistantStarted(endSource, responseId) {
  isAssistantSpeaking = true;
  dashboard.tracker.finish(endSource, responseId);
  updateControls();
}

function addTokenUsage(usage) {
  const total = usage?.total_tokens;
  if (Number.isFinite(total)) {
    metrics.tokens += total;
    elements.tokenMetric.textContent = metrics.tokens.toLocaleString("ko-KR");
  }
}

function setStatus(text, state = "idle") {
  elements.statusText.textContent = text;
  elements.statusDot.dataset.state = state;
}

function showError(message) {
  elements.error.textContent = message;
  elements.error.hidden = !message;
}

function isModeConfigured(mode = selectedMode) {
  return healthData?.modes?.[mode]?.configured ?? true;
}

function renderLivekitChecklist() {
  if (!elements.livekitChecklist) return;
  const items = livekitHealth().checklist || [];
  elements.livekitChecklist.replaceChildren();
  items.forEach((item) => {
    const li = document.createElement("li");
    li.textContent = `${item.done ? "✓" : "○"} ${item.label}`;
    elements.livekitChecklist.append(li);
  });
}

function updateControls() {
  const busy = isConnecting || uiConnected;
  const clawopsMode = selectedMode === "clawops";
  const livekitMode = isLivekitMode();
  const gptLiveMode = selectedMode === "gpt_live_phone";
  const phoneMode = clawopsMode || livekitMode;
  const sohriMode = selectedMode === "sohri";
  const outbound = clawopsMode
    ? phoneDirection === "outbound"
    : livekitDirection === "outbound";
  const needsOutboundNumber = phoneMode && outbound && (
    clawopsMode
      ? !elements.phoneNumber.value.trim()
      : !elements.livekitNumber?.value.trim()
  );
  elements.start.disabled = busy || !isModeConfigured() || needsOutboundNumber || (sohriMode && (!healthData || loadingSohriOptions));
  elements.stop.disabled = !busy;
  elements.mute.disabled = !uiConnected || phoneMode;
  elements.messageInput.disabled = phoneMode;
  elements.send.disabled = phoneMode || !activeSession || !uiConnected || Boolean(dashboard.tracker.pending) || isAssistantSpeaking || Boolean(activeSession?.turnPending);
  elements.send.textContent = dashboard.tracker.pending ? "측정 중…" : "이 문장 보내기";
  elements.modeButtons.forEach((button) => {
    button.disabled = busy;
  });
  elements.sessionPanel.classList.toggle("phone-mode", phoneMode);
  elements.sohriSettings.hidden = !sohriMode;
  elements.openaiSettings.hidden = selectedMode !== "openai_realtime";
  elements.profile.disabled = busy;
  elements.quick.disabled = busy;
  elements.quick.closest("label").hidden = !elements.profile.value.startsWith("adaptive");
  elements.profileHint.textContent = elements.profile.value.startsWith("adaptive")
    ? elements.quick.checked
      ? "짧은 맞장구는 넘기고, 말씀이 이어지면 브라우저에서 답변 소리를 먼저 멈춥니다."
      : "AI가 말하는 동안 짧은 맞장구는 넘기고, 긴 발화나 새 요청에 말을 멈춥니다."
    : "말소리를 감지하면 진행 중인 AI 답변을 바로 멈춥니다.";
  if (elements.profile.value === "adaptive_server") {
    elements.profileHint.textContent += " 120ms 무음으로 발화를 나누고, 말끝이 미완성이면 최대 2.6초 기다립니다.";
  }
  elements.sohriSettings.disabled = busy || loadingSohriOptions;
  elements.sohriCancel.hidden = !sohriMode || !uiConnected;
  elements.tokenLabel.textContent = sohriMode ? "AI 응답" : "OpenAI 토큰";
  elements.phoneSettings.hidden = !clawopsMode;
  elements.phoneProfile.disabled = busy;
  const optimizedPhone = clawopsMode && elements.phoneProfile.value === "adaptive_server";
  elements.phoneMetrics.hidden = !optimizedPhone;
  elements.livePanel.hidden = optimizedPhone;
  elements.phoneProfileHint.textContent = optimizedPhone
    ? "120ms 무음으로 발화를 나눕니다. 짧은 맞장구는 넘기고, 끼어들면 AI가 빠르게 말을 멈춥니다."
    : "OpenAI가 말의 의미로 응답 시점을 판단하고, 말소리를 감지하면 답변을 멈춥니다.";
  if (elements.livekitSettings) elements.livekitSettings.hidden = !livekitMode;
  elements.phoneDestination.hidden = !outbound || !clawopsMode;
  elements.phoneNumber.disabled = busy;
  elements.phoneDirections.forEach((input) => {
    input.disabled = busy;
    input.checked = input.value === phoneDirection;
  });
  elements.phoneFromNumber.textContent = healthData?.modes?.clawops?.fromNumber || "설정 필요";
  elements.phoneHelp.textContent = outbound
    ? "전화를 걸면 입력한 번호로 전화가 옵니다. 전화를 받아 AI와 대화해 주세요."
    : "수신 대기를 시작한 뒤 내 070 번호로 전화해 주세요. 착신이 SIP로 설정된 번호는 발신 전화로 먼저 시험하세요.";
  if (elements.livekitDestination) {
    elements.livekitDestination.hidden = !livekitMode || !outbound;
  }
  if (elements.livekitNumber) elements.livekitNumber.disabled = busy;
  elements.livekitDirections?.forEach((input) => {
    input.disabled = busy;
    input.checked = input.value === livekitDirection;
  });
  const livekit = livekitHealth();
  if (elements.livekitLegend) {
    elements.livekitLegend.textContent = gptLiveMode
      ? "LiveKit SIP (모드 06 · GPT-Live)"
      : "LiveKit SIP (모드 05 · Realtime)";
  }
  if (elements.livekitFromNumber) {
    elements.livekitFromNumber.textContent =
      livekit.fromNumber
      || healthData?.modes?.clawops?.fromNumber
      || "설정 필요";
  }
  if (elements.livekitSipUri) {
    elements.livekitSipUri.textContent = livekit.sipUri || healthData?.modes?.livekit_phone?.sipUri || "—";
  }
  if (elements.livekitAgentName) {
    elements.livekitAgentName.textContent = livekit.agentName || "설정 필요";
  }
  if (elements.livekitHelp) {
    if (gptLiveMode && outbound) {
      elements.livekitHelp.textContent = "발신은 GPT-Live 워커를 먼저 dispatch한 뒤 같은 방으로 SIP 전화를 겁니다. 05 워커와 이름이 달라야 합니다.";
    } else if (gptLiveMode) {
      elements.livekitHelp.textContent = "착신 안내를 누르면 070 착신 규칙을 GPT-Live 워커로 바꿉니다. 그 다음 휴대폰에서 070으로 거세요. 05 착신 안내를 누르면 규칙이 다시 Realtime 워커로 돌아갑니다.";
    } else if (outbound) {
      elements.livekitHelp.textContent = "아웃바운드는 gpt-realtime-2.1 워커를 dispatch한 뒤 CreateSIPParticipant로 발신합니다. trunk는 TLS여야 합니다.";
    } else {
      elements.livekitHelp.textContent = "인바운드: ClawOps SIP(TLS) → LiveKit trunk → gpt-realtime-2.1 워커. 휴대폰에서 070으로 걸어 테스트하세요.";
    }
  }
  if (livekitMode) renderLivekitChecklist();
  elements.mute.hidden = phoneMode;
  elements.messageForm.hidden = phoneMode;
  elements.metricsPanel.hidden = phoneMode;
  if (clawopsMode) {
    elements.start.textContent = outbound ? "전화 걸기" : "수신 대기 시작";
  } else if (gptLiveMode) {
    elements.start.textContent = outbound ? "GPT-Live 발신" : "GPT-Live 착신 안내";
  } else if (livekitMode) {
    elements.start.textContent = outbound ? "SIP 발신" : "인바운드 점검 시작";
  } else {
    elements.start.textContent = "대화 시작";
  }
}

function clearTranscript() {
  clearConformer(selectedMode === "sohri" && uiConnected);
  transcriptNodes.clear();
  elements.transcript.replaceChildren();
  const emptyMessage = document.createElement("p");
  emptyMessage.className = "empty-message";
  emptyMessage.textContent = "대화를 시작하면 메시지가 여기에 표시됩니다.";
  elements.transcript.append(emptyMessage);
}

const transcriptNodes = new Map();

function upsertTranscript({ id, role, text }) {
  elements.transcript.querySelector(".empty-message")?.remove();
  let item = transcriptNodes.get(id);
  if (!item || !item.isConnected) {
    item = document.createElement("article");
    item.className = `message ${role === "user" ? "user" : "agent"}`;
    const label = document.createElement("span");
    label.className = "message-role";
    label.textContent = role === "user" ? "어르신" : "퐁이";
    const content = document.createElement("p");
    item.append(label, content);
    elements.transcript.append(item);
    transcriptNodes.set(id, item);
  }
  item.querySelector("p").textContent = text;
  elements.transcript.scrollTop = elements.transcript.scrollHeight;
}

function showCurrentV4Line(message) {
  const text = typeof message === "string" ? message.trim() : "";
  if (!text) return;
  transcriptNodes.clear();
  elements.transcript.replaceChildren();
  const item = document.createElement("article");
  item.className = "message agent";
  const label = document.createElement("span");
  label.className = "message-role";
  label.textContent = "이번 턴";
  const content = document.createElement("p");
  content.textContent = text;
  item.append(label, content);
  elements.transcript.append(item);
}

function appendMessage(role, message) {
  const text = typeof message === "string" ? message.trim() : "";
  if (!text) return;

  elements.transcript.querySelector(".empty-message")?.remove();
  const item = document.createElement("article");
  item.className = `message ${role === "user" ? "user" : "agent"}`;

  const label = document.createElement("span");
  label.className = "message-role";
  label.textContent = role === "user" ? "나" : MODE_INFO[selectedMode].provider;

  const content = document.createElement("p");
  content.textContent = text;

  item.append(label, content);
  elements.transcript.append(item);
  elements.transcript.scrollTop = elements.transcript.scrollHeight;
  return item;
}

function resetSessionUi(reason = "연결 종료") {
  if (selectedMode === "sohri") {
    showSohriSettings(null);
    showSohriInput();
  }
  activeSession = null;
  currentRunId = null;
  isConnecting = false;
  uiConnected = false;
  isMuted = false;
  isAssistantSpeaking = false;
  dashboard.endSession();
  elements.mute.textContent = "마이크 끄기";
  elements.modeBadge.textContent = "IDLE";
  elements.sessionId.textContent = "세션 없음";
  setStatus(reason, "idle");
  updateControls();
}

function markConnected(sessionId) {
  uiConnected = true;
  isConnecting = false;
  elements.sessionId.textContent = sessionId || "세션 연결됨";
  elements.modeBadge.textContent = "듣는 중";
  setStatus("연결됨", "connected");
  markConnectedMetric();
  updateControls();
}

function handleUnexpectedDisconnect(runId, reason = "연결 종료") {
  if (runId !== currentRunId) return;
  resetSessionUi(reason);
}

function modeModel(mode) {
  return healthData?.modes?.[mode]?.model || MODE_INFO[mode].fallbackModel;
}

// Records and comparison cards share this name, so settings are never averaged together.
function measuredModel(mode) {
  const model = modeModel(mode);
  if (mode === "openai_realtime") {
    const quick = elements.profile.value.startsWith("adaptive") && elements.quick.checked;
    return `${model} · ${elements.profile.selectedOptions[0].textContent}${quick ? " · 빠른 중단" : ""}`;
  }
  if (mode === "sohri") {
    return model + { epd: "", conformer: " · Conformer", barge_in: " · Conformer 끼어들기" }[readSohriInput()];
  }
  return model;
}

function selectMode(mode) {
  if (!MODE_INFO[mode] || isConnecting || uiConnected) return;
  selectedMode = mode;
  elements.modeButtons.forEach((button) => {
    const active = button.dataset.mode === mode;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });

  elements.providerLabel.textContent = MODE_INFO[mode].provider;
  elements.modelLabel.textContent = modeModel(mode);
  const missing = healthData?.modes?.[mode]?.missing || [];
  elements.modeDescription.textContent = missing.length
    ? `${MODE_INFO[mode].description} 설정 필요: ${missing.join(", ")}`
    : MODE_INFO[mode].description;
  showError("");
  clearTranscript();
  if (mode === "sohri" && healthData && isModeConfigured() && !loadingSohriOptions) {
    loadingSohriOptions = true;
    loadSohriOptions(requestJson).finally(() => {
      loadingSohriOptions = false;
      updateControls();
    });
  }
  resetMetrics();
  dashboard.selectMode(mode);
  setStatus("연결 대기", "idle");
  updateControls();
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: { Accept: "application/json", ...options.headers },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(data.detail)
      ? data.detail.map((item) => item.msg).join(" · ") : data.detail;
    throw new Error(detail || `요청 실패 (HTTP ${response.status})`);
  }
  return data;
}

async function getElevenLabsSessionConfig(mode) {
  return requestJson(`/api/session?mode=${encodeURIComponent(mode)}`, {
    method: "POST",
  });
}

function buildElevenLabsOptions(session, runId, meterStream) {
  let hasAgentSpoken = false;
  let textEcho = null;
  let userVoiced = false;
  let lastLoudAt = null;
  const seenUserEvents = new Set();
  const audioContext = new AudioContext();
  if (audioContext.state === "suspended") audioContext.resume();
  const analyser = audioContext.createAnalyser();
  analyser.fftSize = 2048;
  const samples = new Float32Array(analyser.fftSize);
  audioContext.createMediaStreamSource(meterStream).connect(analyser);
  const meter = setInterval(() => {
    if (runId !== currentRunId || isMuted || isAssistantSpeaking) return;
    analyser.getFloatTimeDomainData(samples);
    let energy = 0;
    for (const value of samples) energy += value * value;
    if (Math.sqrt(energy / samples.length) >= 0.02) {
      userVoiced = true;
      lastLoudAt = performance.now();
    }
  }, 50);
  const stopMeter = () => {
    clearInterval(meter);
    meterStream.getTracks().forEach((track) => track.stop());
    if (audioContext.state !== "closed") audioContext.close();
  };
  const callbacks = {
    connectionType: "webrtc",
    onConnect: ({ conversationId }) => {
      if (runId === currentRunId) markConnected(conversationId);
    },
    onDisconnect: () => handleUnexpectedDisconnect(runId),
    onError: (message) => {
      if (runId !== currentRunId) return;
      dashboard.tracker.cancel("failed");
      showError(
        typeof message === "string" ? message : "ElevenLabs 대화 중 오류가 발생했습니다.",
      );
    },
    onOutgoingEvent: (event) => {
      if (runId === currentRunId && event.type === "user_message") {
        textEcho = { text: event.text, at: performance.now() };
      }
    },
    onVadScore: ({ vadScore }) => {
      if (runId !== currentRunId || isMuted) return;
      if (vadScore >= 0.6) dashboard.tracker.cancel("interrupted");
    },
    onMessage: ({ message, role, source, event_id }) => {
      if (runId !== currentRunId) return;
      const isUser = role === "user" || source === "user";
      if (isUser) {
        if (!message?.trim()) return;
        if (event_id != null && seenUserEvents.has(event_id)) return;
        if (event_id != null) seenUserEvents.add(event_id);
        if (textEcho?.text === message && performance.now() - textEcho.at < 30000) {
          textEcho = null;
          return;
        }
      } else if (!hasAgentSpoken && !dashboard.tracker.pending) {
        // Lock text submission during an unsolicited greeting's generation,
        // before its speaking callback has arrived.
        isAssistantSpeaking = true;
        updateControls();
      }
      appendMessage(isUser ? "user" : "agent", message);
    },
    onModeChange: ({ mode }) => {
      if (runId !== currentRunId) return;
      elements.modeBadge.textContent =
        mode === "speaking" ? "AGENT 말하는 중" : "듣는 중";
      isAssistantSpeaking = mode === "speaking";
      if (isAssistantSpeaking) {
        hasAgentSpoken = true;
        // The SDK vad score falls in the same moment speaking begins, so it
        // measured a few milliseconds. Anchor to the last local mic energy.
        const voicedAt = lastLoudAt;
        const heardUser = userVoiced && voicedAt !== null;
        userVoiced = false;
        lastLoudAt = null;
        if (heardUser && performance.now() - voicedAt >= 80) {
          noteUserTurn("voice", "elevenlabs.local_vad.speech_end", { at: voicedAt });
          noteAssistantStarted("elevenlabs.onModeChange.speaking");
        }
      }
      updateControls();
    },
    onStatusChange: ({ status }) => {
      if (runId !== currentRunId) return;
      if (status === "connecting") setStatus("연결 중…", "connecting");
      if (status === "disconnecting") setStatus("종료 중…", "connecting");
    },
  };

  const options = session.conversationToken
    ? { ...callbacks, conversationToken: session.conversationToken }
    : session.agentId
      ? { ...callbacks, agentId: session.agentId }
      : null;
  if (!options) {
    stopMeter();
    throw new Error("서버가 올바른 ElevenLabs 연결 정보를 반환하지 않았습니다.");
  }
  return { options, stopMeter };
}

async function startElevenLabsSession(mode, runId) {
  const sessionConfig = await getElevenLabsSessionConfig(mode);
  const { Conversation } = await import("https://esm.sh/@elevenlabs/client@1.23.0");
  if (runId !== currentRunId) throw new Error("연결이 취소되었습니다.");

  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error("이 브라우저에서는 마이크를 사용할 수 없습니다.");
  }
  const meterStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  if (runId !== currentRunId) {
    meterStream.getTracks().forEach((track) => track.stop());
    throw new Error("연결이 취소되었습니다.");
  }

  const { options, stopMeter } = buildElevenLabsOptions(sessionConfig, runId, meterStream);
  const conversation = await Conversation.startSession(options);
  return {
    id: conversation.getId?.() || sessionConfig.conversationId,
    end: async () => {
      stopMeter();
      await conversation.endSession();
    },
    setMuted: (muted) => conversation.setMicMuted(muted),
    sendText: (message) => conversation.sendUserMessage(message),
  };
}

function sendRealtimeEvent(dataChannel, event) {
  if (dataChannel.readyState !== "open") {
    throw new Error("OpenAI Realtime 데이터 채널이 열려 있지 않습니다.");
  }
  dataChannel.send(JSON.stringify(event));
}

function requestInitialRealtimeGreeting(dataChannel) {
  sendRealtimeEvent(dataChannel, {
    type: "response.create",
    response: {
      input: [],
      output_modalities: ["audio"],
      metadata: { purpose: "initial_greeting" },
      instructions:
        "지금 대화를 먼저 시작하세요. 어르신께 짧고 따뜻한 안부 인사를 건네고, 오늘 기분이나 상태를 묻는 질문 하나만 하세요. 특정 문구를 그대로 반복하지 말고 자연스럽게 표현을 달리하세요.",
    },
  });
}

elements.profile.addEventListener("change", updateControls);
elements.quick.addEventListener("change", updateControls);
[elements.profile, elements.quick, elements.sohriInput].forEach((input) => {
  input.addEventListener("change", () => dashboard.refresh());
});

async function startOpenAIRealtimeSession(runId) {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error("이 브라우저에서는 마이크를 사용할 수 없습니다.");
  }

  const profile = elements.profile.value;
  const quick = elements.quick.checked && profile.startsWith("adaptive");
  const token = await requestJson(`/api/openai/realtime-token?profile=${encodeURIComponent(profile)}`, { method: "POST" });
  if (token.profile !== profile) throw new Error("서버가 선택한 턴 설정을 적용하지 못했습니다. 서버를 다시 시작해 주세요.");
  if (runId !== currentRunId) throw new Error("연결이 취소되었습니다.");
  const mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  if (runId !== currentRunId) {
    mediaStream.getTracks().forEach((track) => track.stop());
    throw new Error("연결이 취소되었습니다.");
  }
  const peerConnection = new RTCPeerConnection();
  const dataChannel = peerConnection.createDataChannel("oai-events");
  const audioElement = document.createElement("audio");
  audioElement.autoplay = true;
  audioElement.hidden = true;
  document.body.append(audioElement);

  const microphoneTrack = mediaStream.getAudioTracks()[0];
  // Prevent ambient sound/VAD from interrupting the assistant's first greeting.
  microphoneTrack.enabled = false;
  peerConnection.addTrack(microphoneTrack, mediaStream);
  peerConnection.ontrack = (event) => {
    const remote = event.streams[0] ?? new MediaStream([event.track]);
    audioElement.muted = Boolean(audio);
    audioElement.srcObject = remote;
    audio?.play(remote).catch(() => showError("브라우저에서 오디오 재생을 허용해 주세요."));
    audioElement.play().catch((error) => {
      console.error("OpenAI Realtime audio playback failed", error);
      showError("브라우저가 Realtime 음성 재생을 막았습니다. 연결을 종료한 뒤 다시 시작해 주세요.");
    });
  };

  let closed = false;
  let sessionId = token.sessionId;
  let initialGreetingRequested = false;
  let initialGreetingCompleted = false;
  let activeAudioResponseId = null;
  const assistantDrafts = new Map();
  const deliveredAssistantItems = new Set();
  let audio;
  const finishPlayback = (responseId) => {
    if (activeAudioResponseId && activeAudioResponseId !== responseId) return;
    activeAudioResponseId = null;
    isAssistantSpeaking = false;
    elements.modeBadge.textContent = "듣는 중";
    if (initialGreetingRequested && !initialGreetingCompleted) {
      initialGreetingCompleted = true;
      microphoneTrack.enabled = !isMuted;
    }
    updateControls();
  };
  const control = profile.startsWith("adaptive") ? createTurnControl({
    onEnded: finishPlayback,
    quick,
    output: (gain, lagMs) => audio.output(gain, lagMs),
    eagerness: ({ adaptive_low: "low", adaptive_high: "high" })[profile] ?? "auto",
    send: event => sendRealtimeEvent(dataChannel, event),
    decision: action => {
      window.dispatchEvent(new CustomEvent("voice-turn", { detail: action }));
      if (action === "wait") elements.modeBadge.textContent = "이어 말하기 대기";
      if (action === "pause") elements.modeBadge.textContent = "잠시 멈추고 듣는 중";
    },
    begin: (key, at) => noteUserTurn("voice", "openai.input_audio_buffer.speech_stopped", { key, at }),
    onIgnore: speaking => {
      elements.modeBadge.textContent = speaking ? "AGENT 말하는 중" : "듣는 중";
      queueMicrotask(updateControls);
    },
  }) : null;

  const cleanup = () => {
    if (closed) return;
    closed = true;
    control?.close();
    audio?.close();
    dataChannel.close();
    peerConnection.close();
    mediaStream.getTracks().forEach((track) => track.stop());
    audioElement.srcObject = null;
    audioElement.remove();
  };

  const deliverAssistant = (event, fallbackText = "") => {
    const key = event.item_id || event.response_id || `response-${deliveredAssistantItems.size}`;
    if (deliveredAssistantItems.has(key)) return;
    const text = event.transcript || event.text || fallbackText;
    if (!text?.trim()) return;
    deliveredAssistantItems.add(key);
    assistantDrafts.delete(key);
    appendMessage("agent", text);
  };

  dataChannel.onmessage = (messageEvent) => {
    if (closed || runId !== currentRunId) return;
    let event;
    try {
      event = JSON.parse(messageEvent.data);
    } catch {
      return;
    }

    if (event.type === "session.created" || event.type === "session.updated") {
      sessionId = event.session?.id || sessionId;
      if (sessionId) elements.sessionId.textContent = sessionId;
    }
    if (event.type === "session.created" && !initialGreetingRequested) {
      initialGreetingRequested = true;
      elements.modeBadge.textContent = "첫 인사 준비 중";
      try {
        requestInitialRealtimeGreeting(dataChannel);
      } catch (error) {
        microphoneTrack.enabled = !isMuted;
        showError(
          error instanceof Error
            ? error.message
            : "OpenAI Realtime 첫 인사를 요청하지 못했습니다.",
        );
      }
    }

    control?.event(event);
    if (event.type === "input_audio_buffer.speech_started") {
      elements.modeBadge.textContent = "사용자 말하는 중";
      dashboard.tracker.cancel("interrupted");
      updateControls();
    }
    if (event.type === "input_audio_buffer.speech_stopped") {
      elements.modeBadge.textContent = "응답 대기";
      if (!control) noteUserTurn("voice", "openai.input_audio_buffer.speech_stopped", { key: event.item_id });
    }
    if (event.type === "conversation.item.input_audio_transcription.completed") {
      appendMessage("user", event.transcript);
    }
    if (event.type === "response.created") {
      elements.modeBadge.textContent = "생성 중";
      const greeting = event.response?.metadata?.purpose === "initial_greeting"
        || (initialGreetingRequested && !initialGreetingCompleted && !dashboard.tracker.pending);
      dashboard.tracker.bindResponse(event.response?.id, { greeting });
      isAssistantSpeaking = true;
      updateControls();
    }
    if (event.type === "output_audio_buffer.started") {
      elements.modeBadge.textContent = "AGENT 말하는 중";
      activeAudioResponseId = event.response_id;
      noteAssistantStarted("openai.output_audio_buffer.started", event.response_id);
    }
    if (event.type === "output_audio_buffer.stopped" || event.type === "output_audio_buffer.cleared") {
      if (!control?.trailing) finishPlayback(event.response_id);
    }
    if (
      event.type === "response.output_audio_transcript.delta" ||
      event.type === "response.output_text.delta"
    ) {
      const key = event.item_id || event.response_id || "current";
      assistantDrafts.set(key, `${assistantDrafts.get(key) || ""}${event.delta || ""}`);
    }
    if (
      event.type === "response.output_audio_transcript.done" ||
      event.type === "response.output_text.done"
    ) {
      const key = event.item_id || event.response_id || "current";
      deliverAssistant(event, assistantDrafts.get(key) || "");
    }
    if (event.type === "response.done") {
      addTokenUsage(event.response?.usage);
      if (["failed", "cancelled", "incomplete"].includes(event.response?.status)) {
        dashboard.tracker.cancel("failed", event.response?.id);
        isAssistantSpeaking = false;
        elements.modeBadge.textContent = "듣는 중";
        if (!initialGreetingCompleted) {
          initialGreetingCompleted = true;
          microphoneTrack.enabled = !isMuted;
        }
        if (event.response?.status === "failed") showError(event.response?.status_details?.error?.message || "응답 생성에 실패했습니다.");
        updateControls();
      }
    }
    if (event.type === "error") {
      // Generation can finish in the time between response.cancel and its
      // receipt. A confirmed playback clear still ends that interruption.
      if (control?.isSettledCancellation(event)) return;
      dashboard.tracker.cancel("failed");
      isAssistantSpeaking = false;
      if (initialGreetingRequested && !initialGreetingCompleted) {
        microphoneTrack.enabled = !isMuted;
      }
      console.error("OpenAI Realtime event error", event);
      showError(event.error?.message || "OpenAI Realtime 오류가 발생했습니다.");
      updateControls();
    }
  };

  peerConnection.onconnectionstatechange = () => {
    const state = peerConnection.connectionState;
    if (["failed", "disconnected", "closed"].includes(state) && !closed) {
      cleanup();
      handleUnexpectedDisconnect(runId, `Realtime ${state}`);
    }
  };

  const channelReady = new Promise((resolve, reject) => {
    const timeoutId = window.setTimeout(
      () => reject(new Error("OpenAI Realtime 연결 시간이 초과됐습니다.")),
      15000,
    );
    dataChannel.addEventListener(
      "open",
      () => {
        window.clearTimeout(timeoutId);
        resolve();
      },
      { once: true },
    );
    dataChannel.addEventListener(
      "error",
      () => {
        window.clearTimeout(timeoutId);
        reject(new Error("OpenAI Realtime 데이터 채널 연결에 실패했습니다."));
      },
      { once: true },
    );
  });

  try {
    if (control) audio = monitorCall(mediaStream, control.loud);
    const offer = await peerConnection.createOffer();
    await peerConnection.setLocalDescription(offer);
    const sdpResponse = await fetch("https://api.openai.com/v1/realtime/calls", {
      method: "POST",
      body: offer.sdp,
      headers: {
        Authorization: `Bearer ${token.clientSecret}`,
        "Content-Type": "application/sdp",
      },
    });
    if (!sdpResponse.ok) {
      const detail = await sdpResponse.text();
      throw new Error(
        `OpenAI Realtime SDP 연결 실패 (HTTP ${sdpResponse.status}): ${detail.slice(0, 180)}`,
      );
    }
    await peerConnection.setRemoteDescription({
      type: "answer",
      sdp: await sdpResponse.text(),
    });
    await channelReady;
  } catch (error) {
    cleanup();
    throw error;
  }

  if (runId === currentRunId) markConnected(sessionId || `${token.model} · ${token.voice}`);
  return {
    id: sessionId,
    get turnPending() { return control?.pending; },
    end: async () => cleanup(),
    setMuted: (muted) => {
      microphoneTrack.enabled = !muted;
    },
    sendText: (message) => {
      sendRealtimeEvent(dataChannel, {
        type: "conversation.item.create",
        item: {
          type: "message",
          role: "user",
          content: [{ type: "input_text", text: message }],
        },
      });
      sendRealtimeEvent(dataChannel, { type: "response.create" });
    },
  };
}


async function startClawopsSession(runId) {
  const data = await requestJson("/api/clawops/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      mode: phoneDirection,
      profile: elements.phoneProfile.value,
      toNumber: phoneDirection === "outbound" ? normalizePhoneNumber(elements.phoneNumber.value) : "",
    }),
  });
  return attachPhoneSession(runId, data);
}

function renderPhoneMetrics(values) {
  const count = n => Number.isFinite(n) ? `${n}회` : "—";
  for (const [node, value] of [
    [elements.phoneResponse, formatDuration(values?.lastResponseMs)],
    [elements.phoneStop, formatDuration(values?.lastStopMs)],
    [elements.phoneIgnored, count(values?.ignored)],
    [elements.phoneInterrupted, count(values?.interrupted)],
  ]) {
    if (node.textContent !== value) node.textContent = value;
  }
}

function attachPhoneSession(runId, data) {
  let previousStatus = null;
  let previousCallId = null;
  const session = createPhoneSession(requestJson, data, {
    onStatus: (status) => {
      if (runId !== currentRunId) return;
      const presentation = phoneStatusLabel(status);
      if (status.profile === "adaptive_server" || status.profile === "legacy") {
        elements.phoneProfile.value = status.profile;
      }
      // A listener can accept several calls. Retain the last reading between calls.
      if (status.callId && status.callId !== previousCallId) {
        previousCallId = status.callId;
        renderPhoneMetrics();
      }
      if (status.turnMetrics) renderPhoneMetrics(status.turnMetrics);
      showError(status.error || "");
      if (status.status !== previousStatus) {
        let message = presentation.label;
        if (status.status === "listening") message += ` · ${status.fromNumber}로 전화해 주세요.`;
        if (["connecting", "queued"].includes(status.status) && status.toNumber) {
          message += ` · ${status.fromNumber} → ${status.toNumber}`;
        }
        appendMessage("agent", message);
        previousStatus = status.status;
      }
      if (!status.active) {
        handleUnexpectedDisconnect(runId, presentation.label);
        return;
      }
      uiConnected = true;
      isConnecting = false;
      elements.sessionId.textContent = status.callId || status.fromNumber;
      elements.modeBadge.textContent = presentation.badge;
      setStatus(presentation.label, presentation.state);
      updateControls();
    },
    onError: () => {
      if (runId === currentRunId) showError("전화 상태를 확인하지 못했습니다. 연결을 확인해 주세요. 종료 버튼으로 다시 종료할 수 있습니다.");
    },
  });
  if (runId === currentRunId) clearTranscript();
  session.start();
  return {
    ...session,
    setMuted: () => {},
    sendText: () => {
      throw new Error("전화 모드에서는 텍스트 입력을 지원하지 않습니다.");
    },
  };
}


async function watchCallTranscript(runId, roomName) {
  const tokenInfo = await requestJson("/api/livekit-phone/token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ roomName }),
  });
  return connectLivekitTranscript({
    serverUrl: tokenInfo.serverUrl,
    token: tokenInfo.participantToken,
    isCurrent: () => currentRunId === runId,
    onSegment: (segment) => upsertTranscript(segment),
  });
}

function followInboundTranscript(runId, transcript) {
  const deadline = Date.now() + 180000;
  void (async () => {
    while (!transcript.stopped && currentRunId === runId && Date.now() < deadline) {
      try {
        const found = await requestJson("/api/livekit-phone/active-room");
        if (found.roomName) {
          const watch = await watchCallTranscript(runId, found.roomName);
          if (transcript.stopped || currentRunId !== runId) {
            await watch.stop();
            return;
          }
          transcript.watch = watch;
          appendMessage("agent", `대화 글 수신 중 (${found.roomName}).`);
          return;
        }
      } catch (error) {
        console.warn(error);
      }
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  })();
}

async function startLivekitSession(runId) {
  const gptLiveMode = selectedMode === "gpt_live_phone";
  const livekit = livekitHealth();
  clearTranscript();
  if (livekitDirection === "outbound") {
    const toNumber = elements.livekitNumber.value.trim();
    const data = await requestJson(`${livekitApiPrefix()}/outbound`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ toNumber }),
    });
    const models = data.voiceModel && data.backendModel
      ? ` · ${data.voiceModel} + ${data.backendModel}`
      : "";
    appendMessage(
      "agent",
      `LiveKit SIP 발신${gptLiveMode ? " (GPT-Live)" : ""}: ${data.fromNumber || "070"} → ${data.toNumber} (room ${data.roomName}` +
        (data.agentName ? `, agent ${data.agentName}` : "") +
        `${models}). ${data.note || "워커가 떠 있어야 대화됩니다."}`,
      { trackTurn: false },
    );
    markConnected(data.sipCallId || data.roomName || runId);
    const transcript = { stopped: false, watch: null };
    if (!gptLiveMode && data.roomName) {
      try {
        transcript.watch = await watchCallTranscript(runId, data.roomName);
        appendMessage("agent", "대화 글 수신을 시작했습니다. 말한 내용이 여기에 표시됩니다.");
      } catch (error) {
        appendMessage("agent", `대화 글을 받지 못했습니다. ${error.message || error}`);
      }
    }
    return {
      id: data.sipCallId || data.roomName || runId,
      end: async () => {
        transcript.stopped = true;
        await transcript.watch?.stop();
      },
      setMuted: () => {},
      sendText: () => {
        throw new Error("LiveKit Phone 모드에서는 텍스트 입력을 지원하지 않습니다.");
      },
    };
  }

  const roomName = `${livekit.roomPrefix || "call-"}lab-${runId.slice(0, 8)}`;
  const routed = await requestJson(`${livekitApiPrefix()}/inbound`, { method: "POST" });
  let tokenInfo = null;
  try {
    tokenInfo = await requestJson(`${livekitApiPrefix()}/token`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ roomName }),
    });
  } catch (error) {
    console.warn(error);
  }
  const fromNumber = livekit.fromNumber || healthData?.modes?.clawops?.fromNumber || "070";
  const workerName = routed.agentName || livekit.agentName || (gptLiveMode ? "GPT-Live 워커" : "Realtime 워커");
  const switched = routed.previousAgentName && routed.previousAgentName !== workerName
    ? ` 이전 착신 워커 ${routed.previousAgentName}에서 바꿨습니다.`
    : "";
  appendMessage(
    "agent",
    `착신 규칙을 ${workerName} 로 맞춰 두었습니다.${switched} 휴대폰에서 ${fromNumber} 로 전화하세요.` +
      (gptLiveMode && routed.voiceModel ? ` 음성 ${routed.voiceModel}, 백엔드 ${routed.backendModel}.` : ""),
    { trackTurn: false },
  );
  if (tokenInfo?.participantToken) {
    appendMessage(
      "agent",
      `모니터 토큰 발급됨 (room ${tokenInfo.roomName}). 워커/LiveKit 콘솔에서 SIP 참가자 입장을 확인하세요.`,
      { trackTurn: false },
    );
  } else {
    appendMessage(
      "agent",
      "모니터 토큰은 LiveKit 자격 증명이 준비되면 발급됩니다. 체크리스트의 미완료 항목을 확인하세요.",
      { trackTurn: false },
    );
  }
  renderLivekitChecklist();
  markConnected(roomName);
  const transcript = { stopped: false, watch: null };
  if (!gptLiveMode) {
    appendMessage("agent", "통화가 연결되면 어르신과 퐁이의 말이 여기에 글로 표시됩니다.");
    followInboundTranscript(runId, transcript);
  }
  return {
    id: roomName,
    end: async () => {
      transcript.stopped = true;
      await transcript.watch?.stop();
    },
    setMuted: () => {},
    sendText: () => {
      throw new Error("LiveKit Phone 모드에서는 텍스트 입력을 지원하지 않습니다.");
    },
  };
}

async function startV4Session(runId, tts = "turbo") {
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    throw new Error("이 브라우저에서는 마이크 녹음을 사용할 수 없습니다.");
  }
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  if (runId !== currentRunId) {
    stream.getTracks().forEach((track) => track.stop());
    throw new Error("연결이 취소되었습니다.");
  }
  const audioContext = new AudioContext();
  if (audioContext.state === "suspended") await audioContext.resume();
  const source = audioContext.createMediaStreamSource(stream);
  const analyser = audioContext.createAnalyser();
  analyser.fftSize = 2048;
  source.connect(analyser);
  const samples = new Float32Array(analyser.fftSize);
  const mimeType = ["audio/webm;codecs=opus", "audio/webm"].find((type) => MediaRecorder.isTypeSupported(type)) || "";

  let stopped = false;
  let speaking = false;
  let busy = false;
  let loudFrames = 0;
  let quietFrames = 0;
  let speechStartedAt = 0;
  let recorder = null;
  let chunks = [];
  let playback = null;
  let requestAbort = null;
  let dialogSessionId = "";
  const setMicEnabled = (enabled) => {
    stream.getAudioTracks().forEach((track) => {
      track.enabled = enabled && !isMuted;
    });
  };

  async function requestTurn({ blob, text, greet } = {}) {
    const body = new FormData();
    body.append("tts", tts);
    if (dialogSessionId) body.append("sessionId", dialogSessionId);
    if (greet) body.append("greet", "true");
    if (text) body.append("text", text);
    if (blob) body.append("audio", blob, "speech.webm");
    requestAbort = new AbortController();
    const response = await fetch("/api/v4/turn", { method: "POST", body, signal: requestAbort.signal });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = typeof data.detail === "string" ? data.detail : "";
      throw new Error(detail || `대화 요청에 실패했습니다 (HTTP ${response.status}).`);
    }
    if (data.sessionId) dialogSessionId = data.sessionId;
    return data;
  }

  async function speakReply(data, { measure } = {}) {
    if (!data.audioBase64) throw new Error("음성이 없습니다.");
    isAssistantSpeaking = true;
    updateControls();
    setMicEnabled(false);
    playback?.close();
    playback = playPcmBytes(decodeBase64(data.audioBase64), {
      audioContext,
      onStarted: () => {
        if (measure && runId === currentRunId) noteAssistantStarted("v4.playback");
      },
    });
    if (!playback.started()) throw new Error("음성이 없습니다.");
    if (data.agentText && runId === currentRunId) showCurrentV4Line(data.agentText);
    if (!stopped) await playback.whenFinished();
  }

  async function finishUtterance(endedAt) {
    const recorded = recorder;
    recorder = null;
    speaking = false;
    loudFrames = 0;
    quietFrames = 0;
    if (!recorded || recorded.state === "inactive") return;
    busy = true;
    const blob = await new Promise((resolve) => {
      recorded.addEventListener("stop", () => {
        resolve(new Blob(chunks, { type: recorded.mimeType || "audio/webm" }));
      }, { once: true });
      recorded.stop();
    });
    chunks = [];
    if (stopped || runId !== currentRunId || blob.size < 800 || endedAt - speechStartedAt < 350) {
      busy = false;
      return;
    }
    noteUserTurn("voice", "v4.speech_end", { at: endedAt });
    try {
      const data = await requestTurn({ blob });
      if (runId !== currentRunId || stopped) {
        dashboard.tracker.cancel("cancelled");
        return;
      }
      await speakReply(data, { measure: true });
    } catch (error) {
      if (error?.name === "AbortError" || stopped || runId !== currentRunId) {
        dashboard.tracker.cancel("cancelled");
        return;
      }
      dashboard.tracker.cancel("failed");
      throw error instanceof Error ? error : new Error("답변을 만들지 못했습니다.");
    } finally {
      requestAbort = null;
      busy = false;
      isAssistantSpeaking = false;
      if (!stopped) setMicEnabled(true);
      updateControls();
    }
  }

  const interval = setInterval(() => {
    if (stopped || runId !== currentRunId || busy) return;
    analyser.getFloatTimeDomainData(samples);
    let energy = 0;
    for (const value of samples) energy += value * value;
    const loud = !isMuted && Math.sqrt(energy / samples.length) >= 0.02;
    if (!speaking) {
      loudFrames = loud ? loudFrames + 1 : 0;
      if (loudFrames < 3) return;
      speaking = true;
      quietFrames = 0;
      speechStartedAt = performance.now();
      dashboard.tracker.cancel("interrupted");
      playback?.close();
      playback = null;
      chunks = [];
      recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
      recorder.addEventListener("dataavailable", (event) => {
        if (event.data?.size) chunks.push(event.data);
      });
      recorder.start();
      return;
    }
    const elapsed = performance.now() - speechStartedAt;
    if (loud && elapsed < 20000) {
      quietFrames = 0;
      return;
    }
    quietFrames += loud ? 0 : 1;
    if (quietFrames < 14 && elapsed < 20000) return;
    const endedAt = performance.now() - quietFrames * 50;
    finishUtterance(Math.max(speechStartedAt, endedAt)).catch((error) => {
      if (runId !== currentRunId) return;
      console.error(error);
      showError(error.message || "답변을 만들지 못했습니다.");
    });
  }, 50);

  return {
    id: modeModel(tts === "v4" ? "v4" : "v4_turbo"),
    end: async () => {
      stopped = true;
      clearInterval(interval);
      requestAbort?.abort();
      const activeRecorder = recorder;
      recorder = null;
      if (activeRecorder && activeRecorder.state !== "inactive") activeRecorder.stop();
      playback?.close();
      stream.getTracks().forEach((track) => track.stop());
      if (audioContext.state !== "closed") await audioContext.close();
    },
    setMuted: () => {},
    greet: async () => {
      busy = true;
      try {
        const data = await requestTurn({ greet: true });
        if (runId !== currentRunId || stopped) return;
        await speakReply(data, { measure: false });
      } finally {
        requestAbort = null;
        busy = false;
        isAssistantSpeaking = false;
        if (!stopped) setMicEnabled(true);
        updateControls();
      }
    },
    sendText: async (message) => {
      busy = true;
      try {
        const data = await requestTurn({ text: message });
        if (runId !== currentRunId || stopped) {
          dashboard.tracker.cancel("cancelled");
          return;
        }
        await speakReply(data, { measure: true });
      } catch (error) {
        if (error?.name !== "AbortError") dashboard.tracker.cancel("failed");
        throw error;
      } finally {
        requestAbort = null;
        busy = false;
        isAssistantSpeaking = false;
        if (!stopped) setMicEnabled(true);
        updateControls();
      }
    },
  };
}

async function startSohriSession(runId) {
  clearConformer();
  const settings = readSohriSettings();
  elements.sohriCancel.disabled = true;
  let answers = 0;
  let answer;
  const lines = new Map();
  // Partials and the final transcript of one utterance share a line.
  function showUserLine(text, key, partial) {
    const line = lines.get(key);
    if (line?.isConnected) {
      line.querySelector("p").textContent = text.trim();
      elements.transcript.scrollTop = elements.transcript.scrollHeight;
    } else {
      lines.set(key, appendMessage("user", text));
    }
    lines.get(key).classList.toggle("partial", partial);
    lines.get(key).setAttribute("aria-busy", String(partial));
  }
  const session = createSohriSession(settings, {
    onMic: compareConformer,
    onInput: showSohriInput,
    onSession(data) {
      if (data?.id) elements.sessionId.textContent = data.id;
      if (data?.sohri) showSohriSettings(data.sohri);
    },
    onState(label, busy, cancellable = false) {
      isAssistantSpeaking = busy;
      elements.modeBadge.textContent = label;
      elements.sohriCancel.disabled = !cancellable;
      updateControls();
    },
    onPartial(text, key) {
      showUserLine(text, key, true);
    },
    onTranscript(text, key) {
      if (noteUserTurn("transcript", "sohri.input_audio_transcription.completed", { key })) {
        showUserLine(text, key, false);
      }
    },
    onCaption(text, turn) {
      answers = turn ?? answers + 1;
      elements.tokenMetric.textContent = String(answers);
      answer = appendMessage("agent", text);
    },
    onInterrupted() {
      // The caption holds the whole answer, but only part of it was heard.
      if (answer) answer.querySelector(".message-role").textContent += " · 말하는 중 멈춤";
    },
    onAudio(id, greeting) {
      dashboard.tracker.bindResponse(id, { greeting });
      noteAssistantStarted("sohri.tts_stream_start", id);
    },
    onFailure(message, reason) {
      dashboard.tracker.cancel(reason);
      showError(message);
    },
    onEnd(reason) {
      handleUnexpectedDisconnect(runId, reason);
    },
  }, readSohriInput());
  // Make Stop effective while mic permission, ICE or the SDP request is pending.
  activeSession = session;
  await session.connect();
  return session;
}

async function startSelectedMode() {
  if (activeSession || isConnecting || !isModeConfigured()) return;

  if (selectedMode === "clawops" && phoneDirection === "outbound") {
    try {
      normalizePhoneNumber(elements.phoneNumber.value);
    } catch (error) {
      showError(error.message);
      elements.phoneNumber.focus();
      return;
    }
  }
  if (isLivekitMode() && livekitDirection === "outbound") {
    try {
      normalizePhoneNumber(elements.livekitNumber.value);
    } catch (error) {
      showError(error.message);
      elements.livekitNumber?.focus();
      return;
    }
  }

  const runId = crypto.randomUUID();
  currentRunId = runId;
  isConnecting = true;
  showError("");
  beginMetrics();
  dashboard.beginSession({ mode: selectedMode, model: measuredModel(selectedMode), sessionId: runId });
  setStatus("연결 준비 중…", "connecting");
  elements.modeBadge.textContent = "CONNECTING";
  updateControls();

  try {
    let session;
    if (isLivekitMode()) session = await startLivekitSession(runId);
    else if (selectedMode === "clawops") session = await startClawopsSession(runId);
    else if (selectedMode === "openai_realtime") session = await startOpenAIRealtimeSession(runId);
    else if (selectedMode === "v4_turbo") session = await startV4Session(runId, "turbo");
    else if (selectedMode === "v4") session = await startV4Session(runId, "v4");
    else if (selectedMode === "sohri") session = await startSohriSession(runId);
    else session = await startElevenLabsSession(selectedMode, runId);

    if (currentRunId !== runId) {
      await session.end();
      return;
    }
    activeSession = session;
    if (!uiConnected) markConnected(session.id);
    updateControls();
    if (session.greet) {
      try {
        await session.greet();
      } catch (error) {
        if (currentRunId === runId) {
          showError(error instanceof Error ? error.message : "첫 인사를 만들지 못했습니다.");
        }
      }
    }
  } catch (error) {
    if (currentRunId !== runId) return;
    console.error(error);
    showError(error instanceof Error ? error.message : "음성 엔진 연결에 실패했습니다.");
    resetSessionUi("연결 실패");
  }
}

async function stopSession() {
  if (!activeSession && !isConnecting) return;
  const session = activeSession;
  const runId = currentRunId;
  currentRunId = null;
  activeSession = null;
  elements.stop.disabled = true;
  setStatus("종료 중…", "connecting");
  try {
    await session?.end();
  } catch (error) {
    console.error(error);
    showError(error.message || "세션을 정상적으로 종료하지 못했습니다.");
    if (selectedMode === "clawops" && session) {
      activeSession = session;
      currentRunId = runId;
      uiConnected = true;
      isConnecting = false;
      setStatus("종료 실패 · 다시 종료해 주세요", "connected");
      updateControls();
      return;
    }
  }
  resetSessionUi();
}

async function loadHealth() {
  try {
    healthData = await requestJson("/api/health");
    elements.modeButtons.forEach((button) => {
      const configured = isModeConfigured(button.dataset.mode);
      const state = button.querySelector(".config-state");
      state.textContent = configured ? "준비됨" : "설정 필요";
      state.classList.toggle("ready", configured);
    });
    selectMode(selectedMode);
  } catch (error) {
    console.error(error);
    showError("서버 설정 상태를 확인하지 못했습니다.");
    updateControls();
  }
  // A reload must leave an existing phone call visible and stoppable.
  try {
    const data = await requestJson("/api/clawops/status");
    if (data.active && !activeSession && !isConnecting && !uiConnected) {
      selectMode("clawops");
      phoneDirection = data.mode;
      elements.phoneNumber.value = data.toNumber || "";
      const runId = crypto.randomUUID();
      currentRunId = runId;
      dashboard.beginSession({ mode: "clawops", model: modeModel("clawops"), sessionId: runId });
      activeSession = attachPhoneSession(runId, data);
    }
  } catch (error) {
    console.error(error);
  }
}

elements.modeButtons.forEach((button) => {
  button.addEventListener("click", () => selectMode(button.dataset.mode));
});

elements.start.addEventListener("click", startSelectedMode);
elements.stop.addEventListener("click", stopSession);
elements.sohriCancel.addEventListener("click", () => {
  try {
    activeSession?.cancel();
    elements.sohriCancel.disabled = true;
  } catch (error) {
    showError(error.message);
  }
});

elements.phoneDirections.forEach((input) => {
  input.addEventListener("change", () => {
    phoneDirection = input.value;
    showError("");
    updateControls();
    if (phoneDirection === "outbound") elements.phoneNumber.focus();
  });
});
elements.phoneProfile.addEventListener("change", updateControls);
elements.phoneNumber.addEventListener("input", () => {
  showError("");
  updateControls();
});
elements.phoneNumber.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !elements.start.disabled) {
    event.preventDefault();
    startSelectedMode();
  }
});

elements.mute.addEventListener("click", () => {
  if (!activeSession) return;
  isMuted = !isMuted;
  activeSession.setMuted(isMuted);
  elements.mute.textContent = isMuted ? "마이크 켜기" : "마이크 끄기";
});

elements.messageForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = elements.messageInput.value.trim();
  if (!activeSession || !message || elements.send.disabled) return;
  try {
    noteUserTurn("text", "client.text_send");
    if (selectedMode !== "v4_turbo" && selectedMode !== "v4") appendMessage("user", message);
    await activeSession.sendText(message);
    elements.messageInput.focus();
  } catch (error) {
    dashboard.tracker.cancel("failed");
    showError(error instanceof Error ? error.message : "메시지를 보내지 못했습니다.");
  }
});

document.querySelectorAll("[data-prompt]").forEach((button) => {
  button.addEventListener("click", () => {
    elements.messageInput.value = button.dataset.prompt;
    elements.messageInput.focus();
  });
});

elements.clear.addEventListener("click", clearTranscript);

window.addEventListener("beforeunload", () => {
  dashboard.endSession();
  // Phone calls live on the server; a refreshed page reconnects to their status.
  if (selectedMode !== "clawops") activeSession?.end();
});

resetMetrics();
dashboard.refresh();
updateControls();
elements.livekitDirections?.forEach((input) => {
  input.addEventListener("change", () => {
    if (isConnecting || uiConnected) return;
    livekitDirection = input.value;
    updateControls();
  });
});
elements.livekitNumber?.addEventListener("input", () => updateControls());
loadHealth();

