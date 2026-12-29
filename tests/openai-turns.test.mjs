import test from "node:test";
import assert from "node:assert/strict";
import { createTurnControl, isAcknowledgement } from "../app/static/openai-turns.js";

function rig(t, quick = false) {
  let time = 0;
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const actions = [], sent = [], turns = [], gain = [], endings = [];
  const c = createTurnControl({
    quick, output: (level, lag) => gain.push([time,level,lag]), now: () => time, decision: flag => actions.push(flag), send: msg => sent.push(msg),
    begin: (id, at) => turns.push([id, at]), onIgnore() {}, onEnded: id => endings.push(id),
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
  return { c, actions, sent, turns, gain, endings, fire, advance, start, stop, transcribe, speak, playback };
}

test("Only affirmative backchannels qualify, not questions, refusals or new requests", () => {
  for (const text of ["예, 예.", "그렇지.", "아 그래요", "네!", "그렇죠.", "그러게요.", "음, 그렇구나.", "아, 그래요?", "네 네 네 네"]) assert.ok(isAcknowledgement(text));
  for (const text of ["아니요", "그렇지?", "네, 다시요.", "", "잠시만요", "그만", "네?", "맞아요?", "뭐가 그래요?", "그럼 다음은요", "오늘은요", "아니, 그래요"]) assert.ok(!isAcknowledgement(text));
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

const commit = (r, text) => {
  r.advance(500); r.fire("input_audio_buffer.committed", {item_id:"a"});
  if (text != null) r.transcribe(text);
};

test("Quick mode lowers, pauses, then cancels once speech is surely a new turn", t => {
  const r = rig(t, true);
  r.playback();
  r.speak(460, 0.01);
  assert.deepEqual(r.gain, []);
  r.speak(1500, 0.01);
  assert.deepEqual(r.gain, [[460,0.35,0], [760,0,0]]);
  assert.deepEqual(r.actions, ["soften","pause"]);
  assert.ok(!r.sent.some(e => e.type === "response.cancel"));
  r.speak(400, 0.01);
  assert.deepEqual(r.gain.at(-1), [2000,0,0]);
  assert.deepEqual(r.sent.slice(-2).map(e => e.type), ["response.cancel","output_audio_buffer.clear"]);
  r.fire("output_audio_buffer.cleared", {response_id:"r"});
  r.fire("output_audio_buffer.started", {response_id:"r"});
  r.fire("response.done", {response:{id:"r"}});
  assert.equal(r.gain.length, 3);
  // Long speech doesn't wait for its transcript.
  commit(r);
  assert.deepEqual(r.actions, ["soften","pause","interrupt","respond"]);
  r.fire("response.created", {response:{id:"next"}});
  assert.equal(r.gain.length, 3);
  r.fire("output_audio_buffer.started", {response_id:"next"});
  assert.deepEqual(r.gain.at(-1).slice(1), [1,0]);
});

test("A one-word acknowledgement only lowers the voice, whatever its loudness", t => {
  const r = rig(t, true);
  r.playback(); r.speak(700, 0.01); commit(r, "그렇지.");
  assert.deepEqual(r.gain, [[460,0.35,0], [1200,1,0]]);
  assert.deepEqual(r.actions, ["soften","ignore"]);
  assert.ok(!r.sent.some(e => /cancel|output_audio|create/.test(e.type)));
});

test("A repeated acknowledgement pauses the voice and resumes where it stopped", t => {
  const r = rig(t, true);
  r.playback(); r.speak(600, 0.01); r.advance(300); r.speak(600, 0.01); commit(r, "그렇지, 그렇지.");
  assert.deepEqual(r.actions, ["soften","pause","ignore"]);
  const [paused, resumed] = r.gain.slice(-2);
  assert.equal(paused[1], 0);
  assert.deepEqual(resumed, [2000, 1, 2000 - paused[0]]);
  assert.ok(!r.sent.some(e => /cancel|output_audio|create/.test(e.type)));
});

test("A short request as long as an acknowledgement stops the answer on its transcript", t => {
  const r = rig(t, true);
  r.playback(); r.speak(600, 0.01); commit(r, "그만.");
  assert.deepEqual(r.actions, ["soften","interrupt","respond"]);
  assert.deepEqual(r.gain.at(-1), [1100,0,0]);
  assert.deepEqual(r.sent.slice(-3).map(e => e.type), ["response.cancel","output_audio_buffer.clear","response.create"]);
});

test("Playback stays in overlap handling until a resumed voice catches up", t => {
  const r = rig(t, true);
  r.playback(); r.speak(1000, 0.01);
  r.fire("response.done", {response:{id:"r"}});
  r.fire("output_audio_buffer.stopped", {response_id:"r"});
  commit(r, "네, 네, 네.");
  const lag = r.gain.at(-1)[2];
  assert.equal(lag, 740);
  assert.ok(r.c.trailing);
  assert.deepEqual(r.endings, []);
  assert.notEqual(r.sent.at(-1).type, "session.update");
  r.advance(100); // The server finished 500 ms before the voice resumed.
  assert.notEqual(r.sent.at(-1).type, "session.update");
  r.advance(lag);
  assert.ok(!r.c.trailing);
  assert.deepEqual(r.endings, ["r"]);
  assert.equal(r.sent.at(-1).session.audio.input.turn_detection.type, "semantic_vad");
});

test("A new answer during a resumed tail is not ended by the old tail", t => {
  const r = rig(t, true);
  r.playback(); r.speak(1000, 0.01);
  r.fire("response.done", {response:{id:"r"}});
  r.fire("output_audio_buffer.stopped", {response_id:"r"});
  commit(r, "네, 네, 네.");
  r.fire("response.created", {response:{id:"typed"}});
  r.fire("output_audio_buffer.started", {response_id:"typed"});
  assert.deepEqual(r.gain.at(-1).slice(1), [1,0]);
  const before = r.sent.length;
  r.advance(3000);
  assert.equal(r.sent.length, before);
});

test("A request after the server finished drops the paused remainder without a late clear", t => {
  const r = rig(t, true);
  r.playback(); r.speak(1000, 0.01);
  r.fire("response.done", {response:{id:"r"}});
  r.fire("output_audio_buffer.stopped", {response_id:"r"});
  commit(r, "다시 말해 주세요.");
  assert.ok(!r.sent.some(e => /cancel|output_audio/.test(e.type)));
  assert.deepEqual(r.sent.slice(-2).map(e => e.type), ["session.update","response.create"]);
  assert.equal(r.gain.at(-1)[1], 0);
});

test("Words spoken while a transcript is pending are judged too", t => {
  const r = rig(t, true);
  r.playback(); r.speak(300, 0.01); commit(r);
  r.speak(300, 0.01); r.advance(100); r.transcribe("네.");
  assert.deepEqual(r.actions, ["ignore"]);
  assert.ok(r.c.pending);
  r.advance(400);
  r.fire("input_audio_buffer.committed", {item_id:"b"}); r.transcribe("그만.", "b");
  assert.deepEqual(r.actions, ["ignore","interrupt","respond"]);
});

test("A short noise without words leaves the answer alone, a long one doesn't", t => {
  const r = rig(t, true);
  r.playback(); r.speak(300, 0.01); commit(r, "");
  assert.deepEqual(r.actions, ["ignore"]);
  r.speak(1000, 0.01); r.advance(500);
  r.fire("input_audio_buffer.committed", {item_id:"b"}); r.transcribe("", "b");
  assert.deepEqual(r.actions, ["ignore","soften","pause","interrupt","respond"]);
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

test("Sparse peaks and quiet speech react later, at 620 and 900 ms", t => {
  const r = rig(t, true);
  r.playback();
  r.speak(40, 0.01); r.speak(460, 0.0001); r.speak(40, 0.01);
  assert.deepEqual(r.actions, []);
  r.speak(140, 0.0001);
  assert.deepEqual(r.gain, [[620,0.35,0]]);
  r.speak(300, 0.0001);
  assert.deepEqual(r.gain.at(-1), [900,0,0]);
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
  r.playback(); r.speak(2100, 0.01);
  r.fire("response.done", {response:{id:"r", status:"completed"}});
  r.fire("output_audio_buffer.cleared", {response_id:"other"});
  assert.equal(r.c.isSettledCancellation(stale), false);
  r.fire("output_audio_buffer.cleared", {response_id:"r"});
  assert.equal(r.c.isSettledCancellation(stale), true);
  assert.equal(r.c.isSettledCancellation({error:{code:"server_error"}}), false);
  r.advance(500);
  r.fire("input_audio_buffer.committed", {item_id:"a"});
  assert.equal(r.c.isSettledCancellation(stale), false);
  assert.deepEqual(r.actions, ["soften","pause","interrupt","respond"]);
});

test("A cancellation settled after its short request was already answered stays quiet once", t => {
  const r = rig(t, true);
  const stale = {type:"error", error:{code:"response_cancel_not_active"}};
  r.playback(); r.speak(600, 0.01); commit(r, "그만.");
  r.fire("response.done", {response:{id:"r", status:"completed"}});
  assert.equal(r.c.isSettledCancellation(stale), false);
  r.fire("output_audio_buffer.cleared", {response_id:"r"});
  r.fire("response.created", {response:{id:"next"}});
  assert.equal(r.c.isSettledCancellation(stale), true);
  assert.equal(r.c.isSettledCancellation(stale), false);
});

test("Speech resumed just before an early reply is created replaces that reply", t => {
  const r = shortRig(t);
  r.start(); r.speak(1000); r.stop(); r.transcribe("저녁은 먹었어요.");
  r.start("b"); r.fire("response.created", {response:{id:"early"}});
  r.speak(1500); r.stop("b"); r.transcribe("정리 좀 하려고요.", "b");
  assert.deepEqual(r.sent, [{type:"response.create"}, {type:"response.cancel",response_id:"early"}, {type:"response.create"}]);
});

test("A slow transcript still saves the answer, a missing one ends the wait", t => {
  const r = rig(t, true);
  r.playback(); r.speak(1000, 0.01); commit(r);
  r.advance(1500); r.transcribe("그래요.");
  assert.equal(r.actions.at(-1), "ignore");
  r.speak(1000, 0.01); r.advance(500);
  r.fire("input_audio_buffer.committed", {item_id:"b"});
  r.advance(2499);
  assert.equal(r.actions.at(-1), "pause");
  r.advance(1);
  assert.deepEqual(r.actions.slice(-2), ["interrupt","respond"]);
});
