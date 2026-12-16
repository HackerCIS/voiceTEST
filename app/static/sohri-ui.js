import { buildSohriSession } from "./sohri-client.js";
import { startConformer } from "./conformer.js";

const field = (id) => document.getElementById(`sohri-${id}`);
const scenario = field("scenario");
const voice = field("voice");
const status = field("options-status");
const comparison = document.getElementById("conformer-result");
const text = document.getElementById("conformer-text");
const state = document.getElementById("conformer-status");
let currentComparison;
let loaded = false;

function describe() {
  field("description").textContent = scenario.selectedOptions[0]?.dataset.description || "";
}
scenario.addEventListener("change", describe);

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
