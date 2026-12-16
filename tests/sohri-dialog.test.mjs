import test from "node:test";
import assert from "node:assert/strict";
import { buildSohriSession, createSohriDialog } from "../app/static/sohri-client.js";
import { parseRecords, TurnLatency } from "../app/static/latency.js";

const config = {
  scenarioSlug: "general_conversation", voicePreset: "female_warm", botFirst: true,
  minSpeech: 0.3, endSilence: 1.5, epdTimeout: 7,
};

test("Sohri session uses Korean, numeric EPD values and optional voice", () => {
  assert.deepEqual(buildSohriSession(config), { input_audio_transcription: { language: "ko" }, sohri: config });
  const { sohri } = buildSohriSession({ ...config, voicePreset: "", botFirst: false });
  assert.equal("voicePreset" in sohri, false);
  assert.equal(sohri.botFirst, false);
  for (const invalid of [
    { minSpeech: "0.3" }, { minSpeech: 8 }, { endSilence: 0.09 },
    { endSilence: 5.1 }, { epdTimeout: NaN }, { epdTimeout: 1801 },
  ]) assert.throws(() => buildSohriSession({ ...config, ...invalid }));
});

function harness(t) {
  let time = 0;
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.mock.method(performance, "now", () => time);
  const advance = (ms) => { time += ms; t.mock.timers.tick(ms); };
  const records = [];
  const tracker = new TurnLatency({ onRecord: (record) => records.push(record) });
  tracker.beginSession({ mode: "sohri", sessionId: "test", model: "Sohri Realtime" });
  const callbacks = {
    onState: t.mock.fn(), onEnd: t.mock.fn(), onCaption: t.mock.fn(),
    onTranscript: (_, key) => tracker.start({ key, kind: "transcript", startSource: "transcript" }),
    onAudio(id, greeting) {
      tracker.bindResponse(id, { greeting });
      tracker.finish("sohri.tts_stream_start", id);
    },
    onFailure: t.mock.fn((_, reason) => tracker.cancel(reason)),
  };
  const dialog = createSohriDialog(callbacks);
  t.after(dialog.dispose);
  const send = (type, data = {}) => dialog.receive({ type, ...data });
  const response = (id) => send("response.created", { response: { id } });
  const tts = (id, event, data) => send(`sohri.tts_stream_${event}`, { response_id: id, ...data });
  const done = (id, status = "completed") => send("response.done", { response: { id, status } });
  const state = () => callbacks.onState.mock.calls.at(-1)?.arguments[0];
  return { ...callbacks, send, response, tts, done, advance, records, state, tracker };
}

test("Sohri waits out the remainder of final playback after response.done and dialog_complete", (t) => {
  const h = harness(t);
  h.response("intro");
  h.send("sohri.dialog_text", { response_id: "intro", is_initial: true, text: "안녕하세요" });
  h.tts("intro", "start");
  h.advance(1200);
  h.tts("intro", "end", { duration_ms: 4120 });
  h.send("response.output_audio_transcript.done", { response_id: "intro", transcript: "안녕하세요" });
  h.done("intro");
  h.send("sohri.dialog_complete");
  assert.equal(h.onCaption.mock.callCount(), 1);
  assert.deepEqual(h.records, []);
  h.advance(2919);
  assert.equal(h.state(), "AI 말하는 중");
  assert.equal(h.onEnd.mock.callCount(), 0);
  h.advance(1);
  assert.equal(h.onEnd.mock.callCount(), 1);
});

test("transcript is the reference boundary, the TTS start is the only completion, and records survive reload", (t) => {
  const h = harness(t);
  h.send("input_audio_buffer.speech_stopped");
  h.advance(200);
  const input = { event_id: "e1", transcript: "산책했어요" };
  h.send("conversation.item.input_audio_transcription.completed", input);
  h.advance(100);
  h.send("conversation.item.input_audio_transcription.completed", input);
  h.response("r1");
  h.send("sohri.dialog_text", { response_id: "r1", text: "좋으셨겠어요" });
  assert.deepEqual(h.records, []);
  h.advance(350);
  h.tts("r1", "start");
  h.tts("r1", "start");
  assert.equal(h.records.length, 1);
  assert.equal(h.records[0].latencyMs, 450);
  assert.equal(h.records[0].kind, "transcript");
  assert.deepEqual(parseRecords(JSON.stringify({ version: 1, records: h.records })), h.records);
});

test("user-first opening may be silent, and a text turn may deliver the transcript before TTS", (t) => {
  const h = harness(t);
  h.response("silent");
  h.done("silent");
  assert.equal(h.state(), "듣는 중");
  h.tracker.start({ kind: "text", startSource: "client.text_send" });
  h.response("text");
  h.send("response.output_audio_transcript.done", { response_id: "text", transcript: "반가워요" });
  h.done("text");
  h.send("sohri.dialog_text", { response_id: "text", text: "반가워요" });
  h.tts("text", "start");
  assert.equal(h.onCaption.mock.callCount(), 1);
  assert.equal(h.records[0].kind, "text");
  assert.equal(h.state(), "AI 말하는 중");
});

for (const first of ["aborted", "cancelled"]) {
  test(`Sohri handles cancellation once with ${first} first, even across turns`, (t) => {
    const h = harness(t);
    h.response("old");
    h.tts("old", "start");
    h.tts("old", "end", { duration_ms: 3000 });
    if (first === "aborted") h.tts("old", "aborted");
    else h.done("old", "cancelled");
    assert.equal(h.state(), "듣는 중");
    h.response("new");
    if (first === "aborted") h.done("old", "cancelled");
    else h.tts("old", "aborted");
    h.advance(4000);
    assert.equal(h.state(), "생성 중");
    assert.equal(h.onFailure.mock.callCount(), 1);
  });
}

test("search updates ignore stale sequence numbers, clear on caption and handle failed turns", (t) => {
  const h = harness(t);
  const search = (sequence, status, fallback) =>
    h.send("sohri.web_search_status", { data: { turnId: "turn", sequence, status, fallback } });
  h.response("search");
  search(2, "SEARCHING");
  search(1, "DONE");
  assert.equal(h.state(), "검색 중");
  search(3, "FAILED", true);
  assert.equal(h.state(), "응답 대기");
  search(4, "SEARCHING");
  h.send("sohri.dialog_text", { response_id: "search", text: "답변" });
  assert.notEqual(h.state(), "검색 중");
  h.send("error", { error: { code: "dm_scenario_error", message: "시나리오 오류" } });
  assert.equal(h.onEnd.mock.callCount(), 1);
});

test("an early next response retires the old playback timer and a TTS error releases the controls", (t) => {
  const h = harness(t);
  h.response("a");
  h.tts("a", "start");
  h.tts("a", "end", { duration_ms: 5000 });
  h.advance(4990);
  h.response("b");
  h.tts("b", "start");
  h.advance(20);
  assert.equal(h.state(), "AI 말하는 중");
  h.send("error", { error: { code: "tts_error" } });
  assert.equal(h.state(), "듣는 중");
  assert.equal(h.onFailure.mock.callCount(), 1);
});

test("a late search failure after playback cannot interrupt another turn", (t) => {
  const h = harness(t);
  h.response("a");
  const data = { turnId: "a", status: "SEARCHING", sequence: 1 };
  h.send("sohri.web_search_status", { data });
  h.send("sohri.dialog_text", { response_id: "a", text: "답변" });
  h.tts("a", "start");
  h.tts("a", "end", { duration_ms: 100 });
  h.advance(200);
  h.response("b");
  h.send("sohri.web_search_status", { data: { ...data, status: "FAILED", sequence: 2, fallback: false } });
  assert.equal(h.state(), "생성 중");
  assert.equal(h.onFailure.mock.callCount(), 0);
});
