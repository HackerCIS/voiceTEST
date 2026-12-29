import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate } from "node:timers/promises";
import { createSohriSession } from "../app/static/sohri-client.js";

const settings = { sohri: { scenarioSlug: "test", botFirst: true } };
const answer = "v=0\r\na=setup:active\r\na=ice-lite\r\n";

function harness(t, input) {
  const track = { enabled: true, stop: t.mock.fn() };
  const mic = { getTracks: () => [track], getAudioTracks: () => [track] };
  const audio = { play: t.mock.fn(async () => {}) };
  const sent = [];
  const dc = Object.assign(new EventTarget(), {
    readyState: "connecting",
    send: (data) => sent.push(JSON.parse(data)),
    close: t.mock.fn(),
  });
  const pc = Object.assign(new EventTarget(), {
    iceGatheringState: "gathering",
    createDataChannel(label) { assert.equal(label, "oai-events"); return dc; },
    addTrack(input, stream) { assert.equal(input, track); assert.equal(stream, mic); },
    async createOffer() { return { type: "offer", sdp: "initial offer" }; },
    async setLocalDescription(offer) { this.localDescription = offer; },
    async setRemoteDescription(remote) { this.remoteDescription = remote; },
    close: t.mock.fn(),
  });
  const post = t.mock.fn(async () => new Response(answer));
  const browser = {
    navigator: { mediaDevices: { getUserMedia: async () => mic } },
    Audio: class { constructor() { return audio; } },
    RTCPeerConnection: class { constructor() { return pc; } },
    fetch: post,
  };
  for (const [key, value] of Object.entries(browser)) {
    const original = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    t.after(() => {
      if (original) Object.defineProperty(globalThis, key, original);
      else delete globalThis[key];
    });
  }
  const comparison = { stop: t.mock.fn() };
  const session = createSohriSession(settings, {
    onMic: () => comparison, onState() {}, onAudio() {}, onEnd: assert.fail,
    onFailure: (message) => assert.equal(message, ""),
    onInterrupted() {},
  }, input);
  t.after(() => session.end());
  return { session, track, comparison, pc, dc, post, audio, sent };
}

test("Sohri posts complete ICE SDP, preserves the answer and starts on the open channel", async (t) => {
  const { session, track, pc, dc, post, audio, sent } = harness(t);
  const connecting = session.connect().then(() => session.greet());
  await setImmediate();
  assert.equal(pc.localDescription.sdp, "initial offer");
  assert.equal(post.mock.callCount(), 0);
  pc.localDescription.sdp = "v=0\r\na=candidate:final\r\n";
  pc.iceGatheringState = "complete";
  pc.dispatchEvent(new Event("icegatheringstatechange"));
  await setImmediate();
  assert.equal(post.mock.callCount(), 1);
  const [url, request] = post.mock.calls[0].arguments;
  assert.equal(url, "/api/sohri/connect");
  assert.equal(request.method, "POST");
  assert.equal(request.headers["Content-Type"], "application/sdp");
  assert.equal(request.body, pc.localDescription.sdp);
  assert.deepEqual(pc.remoteDescription, { type: "answer", sdp: answer });
  assert.deepEqual(sent, []);
  dc.readyState = "open";
  dc.dispatchEvent(new Event("open"));
  await connecting;
  assert.deepEqual(sent, [{ type: "session.update", session: settings }, { type: "response.create" }]);

  const stream = {};
  pc.ontrack({ streams: [stream] });
  assert.equal(audio.srcObject, stream);
  assert.equal(audio.play.mock.callCount(), 1);
  dc.onmessage({ data: JSON.stringify({ type: "response.created", response: { id: "r" } }) });
  dc.onmessage({ data: JSON.stringify({ type: "sohri.tts_stream_start", response_id: "r" }) });
  assert.equal(track.enabled, true);
  session.setMuted(true);
  assert.equal(track.enabled, false);
  session.setMuted(false);
  assert.equal(track.enabled, true);
  session.cancel();
  session.sendText("안녕하세요");
  assert.deepEqual(sent.slice(2), [
    { type: "response.cancel" },
    { type: "conversation.item.create", item: { content: [{ type: "input_text", text: "안녕하세요" }] } },
    { type: "response.create" },
  ]);
  await session.end();
  assert.equal(audio.srcObject, null);
});

test("stopping during ICE releases the mic, comparison and RTC resources exactly once", async (t) => {
  const { session, pc, dc, track, comparison, post } = harness(t);
  const connecting = session.connect();
  await setImmediate();
  session.end();
  await assert.rejects(connecting, { name: "AbortError" });
  session.end();
  assert.equal(post.mock.callCount(), 0);
  for (const cleanup of [track.stop, comparison.stop, dc.close, pc.close]) {
    assert.equal(cleanup.mock.callCount(), 1);
  }
});

test("a late microphone grant after stop releases the track without creating an offer", async (t) => {
  const { session, track, pc, post } = harness(t);
  const getMic = navigator.mediaDevices.getUserMedia;
  let grant;
  navigator.mediaDevices.getUserMedia = () => new Promise((resolve) => { grant = resolve; });
  const connecting = session.connect();
  session.end();
  grant(await getMic());
  await assert.rejects(connecting, { name: "AbortError" });
  assert.equal(track.stop.mock.callCount(), 1);
  assert.equal(pc.localDescription, undefined);
  assert.equal(post.mock.callCount(), 0);
});

test("ICE timeout sends collected candidates only, never an empty offer", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const empty = harness(t);
  const rejected = empty.session.connect();
  await setImmediate();
  t.mock.timers.tick(3000);
  await assert.rejects(rejected, /ICE/);
  assert.equal(empty.post.mock.callCount(), 0);
  assert.equal(empty.track.stop.mock.callCount(), 1);
});

test("ICE timeout uses local candidates when one interface is still gathering", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { session, pc, dc, post } = harness(t);
  const connecting = session.connect();
  await setImmediate();
  pc.localDescription.sdp = "v=0\r\na=candidate:local\r\n";
  dc.readyState = "open";
  t.mock.timers.tick(2999);
  assert.equal(post.mock.callCount(), 0);
  t.mock.timers.tick(1);
  await connecting;
  assert.equal(post.mock.calls[0].arguments[1].body, pc.localDescription.sdp);
});

for (const [input, query] of [
  ["epd", ""],
  ["conformer", "?speechInput=conformer"],
  ["barge_in", "?speechInput=conformer&bargeInEnabled=true"],
]) {
  test(`${input} is chosen on the connect URL, not in session.update`, async (t) => {
    const { session, track, pc, dc, post, sent } = harness(t, input);
    pc.iceGatheringState = "complete";
    pc.createOffer = async () => ({ type: "offer", sdp: "v=0\r\na=candidate:local\r\n" });
    dc.readyState = "open";
    await session.connect();
    session.greet();
    assert.equal(post.mock.calls[0].arguments[0], `/api/sohri/connect${query}`);
    assert.deepEqual(sent[0], { type: "session.update", session: settings });
    dc.onmessage({ data: JSON.stringify({ type: "sohri.tts_stream_start", response_id: "r" }) });
    dc.onmessage({ data: JSON.stringify({ type: "sohri.tts_stream_aborted", response_id: "r" }) });
    assert.equal(track.enabled, true);
    assert.equal(sent.length, 2, "MAGO stops its own answer; the client sends nothing");
  });
}
