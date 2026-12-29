import { buildSohriSession } from "./sohri-client.js?v=20261229-bargein";
import { startConformer } from "./conformer.js";

const field = (id) => document.getElementById(`sohri-${id}`);
const scenario = field("scenario");
const voice = field("voice");
const status = field("options-status");
const input = field("input");
const inputHint = field("input-hint");
const INPUT_HINTS = {
  barge_in: "AI가 말하는 중에 말씀하시면 AI가 멈추고 듣습니다. ‘생성 중’에 시작한 말은 MAGO가 놓칠 수 있어요.",
  conformer: "AI의 말이 끝난 뒤 말씀해 주세요. 말하는 동안 자막이 나타납니다.",
  epd: "AI의 말이 끝난 뒤 말씀해 주세요. 자막은 말이 끝난 뒤 나타납니다.",
};
const comparison = document.getElementById("conformer-result");
const text = document.getElementById("conformer-text");
const state = document.getElementById("conformer-status");
let currentComparison;
let loaded = false;

function describe() {
  field("description").textContent = scenario.selectedOptions[0]?.dataset.description || "";
}
scenario.addEventListener("change", describe);

export const readSohriInput = () => input.value;

// Show what session.created confirmed, or the selected option when not in a call.
export function showSohriInput(applied) {
  if (!applied) inputHint.textContent = INPUT_HINTS[input.value];
  else if (applied === input.value) inputHint.textContent = `적용됨 · ${INPUT_HINTS[applied]}`;
  else {
    const name = input.querySelector(`[value="${applied}"]`).textContent;
    inputHint.textContent = `선택한 방식이 적용되지 않아 ‘${name}’로 연결됐습니다. ${INPUT_HINTS[applied]}`;
  }
}
input.addEventListener("change", () => showSohriInput());
showSohriInput();

export async function loadSohriOptions(requestJson) {
  if (loaded) return;
  status.textContent = "시나리오와 음색을 가져오는 중…";
  try {
    const { scenarios, voices } = await requestJson("/api/sohri/options");
    if (scenarios.length) {
      scenario.replaceChildren(...scenarios.map(({ slug, name, description }) => {
        const option = new Option(name, slug, false, slug === "general_conversation");
        option.dataset.description = description;
        return option;
      }));
    }
    for (const { presetCode, presetName } of voices) {
      voice.add(new Option(presetName, presetCode, false, presetCode === "female_warm"));
    }
    describe();
    loaded = true;
    status.textContent = "";
  } catch (error) {
    status.textContent = `${error.message} 자유 대화와 기본 음색으로 시도할 수 있습니다.`;
  }
}

export function readSohriSettings() {
  return buildSohriSession({
    scenarioSlug: scenario.value,
    voicePreset: voice.value,
    botFirst: field("first").checked,
    minSpeech: field("speech").valueAsNumber,
    endSilence: field("silence").valueAsNumber,
    epdTimeout: field("timeout").valueAsNumber,
  });
}

export function showSohriSettings(sohri) {
  if (sohri) status.textContent = sohri.applied ? "시나리오 적용됨" : "설정 적용 대기 중";
  else status.textContent = "";
}

export function clearConformer(active = false) {
  if (active && currentComparison) {
    currentComparison.offset += text.textContent.length;
  } else {
    currentComparison = null;
    comparison.hidden = true;
    state.textContent = "";
  }
  text.textContent = "";
}

export function compareConformer(mic) {
  if (!field("compare").checked) return;
  comparison.hidden = false;
  // Late final results must not overwrite the next run.
  const run = { offset: 0 };
  currentComparison = run;
  const setStatus = (value) => {
    if (currentComparison === run) state.textContent = value;
  };
  return startConformer(mic, {
    onText(value) {
      if (currentComparison !== run) return;
      text.textContent = value.slice(run.offset);
      text.scrollTop = text.scrollHeight;
    },
    onStatus: setStatus,
    onError: setStatus,
  });
}
