import test from "node:test";
import assert from "node:assert/strict";
import { createTurnControl, isAcknowledgement } from "../app/static/openai-turns.js";

function rig(t, quick = false) {
  let time = 0;
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const actions = [], sent = [], turns = [], gain = [];
  const c = createTurnControl({
    quick, silence: muted => gain.push([time,muted]), now: () => time, decision: flag => actions.push(flag), send: msg => sent.push(msg),
    begin: (id, at) => turns.push([id, at]), onIgnore() {},
  });
  const advance = ms => { time += ms; t.mock.timers.tick(ms); };
  const fire = (name, data = {}) => c.event({ type: name, ...data });
  const start = (item_id = "a") => fire("input_audio_buffer.speech_started", { item_id });
  const stop = (item_id = "a") => {
    fire("input_audio_buffer.speech_stopped", { item_id });
    fire("input_audio_buffer.committed", { item_id });
  };
  const transcribe = (transcript, item_id = "a") =>
    fire("conversation.item.input_audio_transcription.completed", { item_id, transcript });
  const speak = (ms, power) => {
    for (let i=0; i<ms; i+=20) { c.loud(time, power); advance(20); }
  };
  const playback = () => {
    fire("response.created", { response: { id:"r" } });
    fire("output_audio_buffer.started", { response_id:"r" });
  };
  t.after(() => c.close());
  return { c, actions, sent, turns, gain, fire, advance, start, stop, transcribe, speak, playback };
}

test("Only affirmative backchannels qualify, not questions, refusals or new requests", () => {
  for (const text of ["예, 예.", "그렇지.", "아 그래요", "네!"]) assert.ok(isAcknowledgement(text));
  for (const text of ["아니요", "그렇지?", "네, 다시요.", "", "잠시만요", "그만"]) assert.ok(!isAcknowledgement(text));
});

test("A short non-overlapping reply still triggers exactly one answer", t => {
  const r = rig(t);
  r.start(); r.speak(300); r.advance(1200); r.stop(); r.transcribe("예.");
  r.stop();
  assert.deepEqual(r.sent,[{type:"response.create"}]);
  assert.deepEqual(r.turns,[["a",1500]]);
});

test("A brief acknowledgement during audio creates no follow-up even with delayed ASR", t => {
  const r = rig(t);
  r.playback(); r.speak(560); r.advance(500);
  r.fire("input_audio_buffer.committed", {item_id:"a"});
  r.fire("output_audio_buffer.stopped", {response_id:"r"});
  r.advance(500); r.transcribe("그래요."); r.advance(4000);
  assert.deepEqual(r.sent.map(s=>s.type), ["session.update", "input_audio_buffer.clear", "input_audio_buffer.commit", "session.update"]);
  assert.equal(r.sent[0].session.audio.input.turn_detection, null);
  assert.equal(r.sent.at(-1).session.audio.input.turn_detection.type, "semantic_vad");
  assert.deepEqual(r.actions,["ignore"]);
  assert.ok(!r.c.pending);
});

test("A sustained interruption cancels generation once and clears playback before replying", t => {
  const r = rig(t);
  r.playback(); r.speak(1200);
  assert.deepEqual(r.sent.slice(2),[{type:"response.cancel",response_id:"r"}, {type:"output_audio_buffer.clear"}]);
  r.fire("output_audio_buffer.cleared",{response_id:"r"});
  r.advance(500); r.fire("input_audio_buffer.committed", {item_id:"a"}); r.transcribe("다시요");
  assert.deepEqual(r.actions,["interrupt","respond"]);
  assert.equal(r.sent.filter(e=>e.type==="response.create").length, 1);
});

test("A short request during already generated audio clears the buffer without cancelling twice", t => {
  const r = rig(t);
  r.playback(); r.fire("response.done", {response:{id:"r"}});
  r.speak(420); r.advance(500); r.fire("input_audio_buffer.committed", {item_id:"a"}); r.transcribe("그만!");
  assert.deepEqual(r.sent.slice(-2),[{type:"output_audio_buffer.clear"}, {type:"response.create"}]);
});

test("Incomplete speech can continue in a second VAD item before a single response", t => {
  const r = rig(t);
  r.start(); r.speak(1400); r.advance(1100); r.stop(); r.transcribe("제가 오늘은…");
  r.advance(900); r.start("b"); r.transcribe("늦은 전사", "a"); r.speak(1100); r.stop("b");
  r.advance(3000);
  assert.deepEqual(r.actions,["wait","resume","respond"]);
  assert.equal(r.sent.length, 1);
  assert.equal(r.turns[0][0],"b");
});

test("A delayed transcript can't block a reply or revive a closed session", t => {
  const r = rig(t);
  r.start(); r.speak(1400); r.stop(); r.advance(1500); r.transcribe("그런데");
  assert.equal(r.sent.length, 1);
  r.start("b"); r.speak(1800); r.stop("b"); r.c.close(); r.advance(5000);
  assert.equal(r.sent.length, 1);
});

test("Quick stop silences the active stream on sustained speech and only reopens for a new response", t => {
  const r = rig(t, true);
  r.playback();
  r.speak(460, 0.01);
  assert.deepEqual(r.gain, []);
  r.speak(400, 0.01);
  assert.deepEqual(r.gain, [[460, true]]);
  assert.deepEqual(r.actions, ["interrupt"]);
  r.fire("output_audio_buffer.cleared", {response_id:"r"});
  r.fire("output_audio_buffer.started", {response_id:"r"});
  r.fire("response.done", {response:{id:"r"}});
  assert.equal(r.gain.length, 1);
  r.fire("response.created", {response:{id:"next"}});
  assert.deepEqual(r.gain.at(-1),[860, false]);
});

test("Soft onsets and tails do not inflate the strong span of a brief acknowledgement", t => {
  const r = rig(t, true);
  r.playback();
  r.speak(120, 0.0001); r.speak(420, 0.01); r.speak(40, 0.0001);
  r.advance(500);
  r.fire("input_audio_buffer.committed", {item_id:"a"}); r.transcribe("Yeah, yeah.");
  assert.deepEqual(r.gain, []);
  assert.deepEqual(r.actions, ["ignore"]);
});

test("Sparse peaks and quiet speech keep the original 620 ms rule", t => {
  const r = rig(t, true);
  r.playback();
  r.speak(40, 0.01); r.speak(460, 0.0001); r.speak(40, 0.01);
  assert.deepEqual(r.actions, []);
  r.speak(140, 0.0001);
  assert.deepEqual(r.gain, [[620,true]]);
  r.c.close(); r.advance(2000);
  assert.ok(!r.sent.some(e=>e.type==="input_audio_buffer.commit"));
});

test("The original profile does not use local gain or fast interruption", t => {
  const r = rig(t, false);
  r.playback(); r.speak(580,0.01);
  assert.deepEqual(r.actions, []);
  r.speak(120,0.01);
  assert.deepEqual(r.gain, []);
  assert.deepEqual(r.actions, ["interrupt"]);
});

const shortVad = {
  type: "server_vad", threshold: 0.45, prefix_padding_ms: 300, silence_duration_ms: 120,
  create_response: false, interrupt_response: false,
};

function shortRig(t) {
  const r = rig(t, true);
  r.fire("session.created", {session: {audio: {input: {
    turn_detection: {...shortVad, idle_timeout_ms: null},
  }}}});
  return r;
}

test("Short silence detection survives a manual overlap and a late update", t => {
  const r = shortRig(t);
  r.playback();
  r.fire("session.updated", {session:{audio:{input:{turn_detection:null}}}});
  r.speak(340); r.advance(500);
  r.fire("input_audio_buffer.committed", {item_id:"a"});
  r.transcribe("예.");
  r.fire("response.done", {response: {id:"r"}});
  r.fire("output_audio_buffer.stopped", {response_id:"r"});
  assert.deepEqual(r.actions, ["ignore"]);
  assert.deepEqual(r.sent.at(-1).session.audio.input.turn_detection, shortVad);
  r.start("b"); r.speak(420); r.advance(200); r.stop("b");
  assert.deepEqual(r.actions, ["ignore", "respond"]);
  assert.equal(r.sent.at(-1).type, "response.create");
});

test("Short silence after an unfinished clause permits a 2.3 s pause and one reply", t => {
  const r = shortRig(t);
  r.start(); r.speak(1000); r.advance(250); r.stop();
  r.advance(450); r.transcribe("제가 오늘은…");
  r.advance(1600);
  assert.deepEqual(r.actions, ["wait"]);
  r.start("b"); r.speak(880); r.advance(210); r.stop("b");
  r.transcribe("집에 있어요.", "b"); r.advance(3500);
  assert.deepEqual(r.actions, ["wait", "resume", "respond"]);
  assert.deepEqual(r.sent, [{type:"response.create"}]);
});

test("A complete sentence triggers a reply on transcription without waiting for the hold timer", t => {
  const r = shortRig(t);
  r.start(); r.speak(1050); r.advance(250); r.stop();
  assert.equal(r.sent.length, 0);
  r.advance(400); r.transcribe("말씀하세요.");
  assert.deepEqual(r.sent, [{type:"response.create"}]);
});

test("Ignore an already-finished cancellation only after the same response has cleared", t => {
  const r = shortRig(t);
  const stale = {type:"error", error:{code:"response_cancel_not_active"}};
  r.playback(); r.speak(550, 0.01);
  r.fire("response.done", {response:{id:"r", status:"completed"}});
  r.fire("output_audio_buffer.cleared", {response_id:"other"});
  assert.equal(r.c.isSettledCancellation(stale), false);
  r.fire("output_audio_buffer.cleared", {response_id:"r"});
  assert.equal(r.c.isSettledCancellation(stale), true);
  assert.equal(r.c.isSettledCancellation({error:{code:"server_error"}}), false);
  r.advance(500);
  r.fire("input_audio_buffer.committed", {item_id:"a"});
  assert.equal(r.c.isSettledCancellation(stale), false);
  assert.deepEqual(r.actions, ["interrupt","respond"]);
});
