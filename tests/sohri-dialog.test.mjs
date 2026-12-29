import test from "node:test";
import assert from "node:assert/strict";
import { appliedInput, buildSohriSession, createSohriDialog } from "../app/static/sohri-client.js";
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
    onInput: t.mock.fn(), onSession: t.mock.fn(), onPartial: t.mock.fn(), onInterrupted: t.mock.fn(),
    onTranscript: t.mock.fn((_, key) => tracker.start({ key, kind: "transcript", startSource: "transcript" })),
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
    assert.equal(h.onInterrupted.mock.callCount(), 1);
  });
}

test("the applied input comes from session.created and falls back to half-duplex EPD", (t) => {
  const h = harness(t);
  const created = (sohri) => {
    h.send("session.created", { session: { id: "s", sohri } });
    return h.onInput.mock.calls.at(-1).arguments[0];
  };
  assert.equal(created({ speechInput: "conformer", bargeInEnabled: true }), "barge_in");
  assert.equal(created({ speechInput: "conformer", bargeInEnabled: false }), "conformer");
  assert.equal(created({ speechInput: "epd", bargeInEnabled: true }), "epd");
  assert.equal(created(undefined), "epd");
  assert.equal(appliedInput(undefined), "epd");
  // Later updates carry the scenario, not the connect options.
  h.send("session.updated", { session: { sohri: { applied: {} } } });
  assert.equal(h.onInput.mock.callCount(), 4);
  assert.equal(h.onSession.mock.callCount(), 5);
});

test("partials replace one utterance by item_id and never trail its final transcript", (t) => {
  const h = harness(t);
  const partial = (item_id, segment_index, transcript) =>
    h.send("sohri.input_audio_transcription.partial", { event_id: Math.random(), item_id, segment_index, transcript });
  const final = (data) => h.send("conversation.item.input_audio_transcription.completed", data);
  partial("a", 0, "오늘");
  partial("a", 1, "오늘 산책");
  partial("a", 0, "오늘 산");
  partial("a", 1, " ");
  final({ item_id: "a", event_id: "e1", transcript: "오늘 산책 다녀왔어요." });
  partial("a", 1, "오늘 산책 다녀");
  // A short utterance can arrive without partials.
  final({ item_id: "b", event_id: "e2", transcript: "네" });
  assert.deepEqual(h.onPartial.mock.calls.map((c) => c.arguments), [["오늘", "a"], ["오늘 산책", "a"]]);
  assert.deepEqual(h.onTranscript.mock.calls.map((c) => c.arguments), [["오늘 산책 다녀왔어요.", "a"], ["네", "b"]]);
});

test("barge-in stops an answer that finished generating and measures the new turn", (t) => {
  const h = harness(t);
  const final = (item_id) =>
    h.send("conversation.item.input_audio_transcription.completed", { item_id, transcript: "말씀" });
  final("first");
  h.response("long");
  h.send("sohri.dialog_text", { response_id: "long", text: "긴 답변" });
  h.advance(2000);
  h.tts("long", "start");
  h.advance(1000);
  h.tts("long", "end", { duration_ms: 9000 });
  h.done("long");
  assert.equal(h.state(), "AI 말하는 중");
  // The order observed on a live MAGO call.
  h.send("sohri.speech_candidate", { data: { activityId: "second" } });
  h.send("input_audio_buffer.speech_started", { item_id: "second" });
  h.tts("long", "aborted", { played_ms: 1000 });
  assert.equal(h.state(), "듣는 중");
  h.send("sohri.input_audio_transcription.partial", { item_id: "second", segment_index: 1, transcript: "말" });
  h.advance(2500);
  final("second");
  h.response("next");
  h.advance(700);
  h.tts("next", "start");
  h.advance(6000);
  assert.equal(h.state(), "AI 말하는 중", "the old playback timer must not end the new answer");
  assert.equal(h.onInterrupted.mock.callCount(), 1);
  assert.deepEqual(h.records.map((r) => [r.status, r.latencyMs]), [["complete", 2000], ["complete", 700]]);
});

test("cancelling before any audio does not mark an answer as interrupted", (t) => {
  const h = harness(t);
  h.response("quiet");
  h.done("quiet", "cancelled");
  h.tts("quiet", "aborted");
  assert.equal(h.state(), "듣는 중");
  assert.equal(h.onInterrupted.mock.callCount(), 0);
});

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
