import test from "node:test";
import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import { startConformer } from "../app/static/conformer.js";

async function harness(t) {
  const sockets = [];
  const statuses = [];
  const errors = [];
  const texts = [];
  const stream = {};
  let encoder, closed = false;
  const original = globalThis.WebSocket;
  t.after(() => {
    globalThis.WebSocket = original;
    delete globalThis.AudioContext;
    delete globalThis.AudioWorkletNode;
  });
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    sent = [];
    constructor(url) {
      assert.equal(url, "wss://op1-api.magovoice.com/stream_conformer/channeltalk");
      sockets.push(this);
    }
    send(data) { this.sent.push(typeof data === "string" ? JSON.parse(data) : data); }
    receive(data) { this.onmessage({ data: JSON.stringify(data) }); }
    close(code = 1000) { this.readyState = 3; this.onclose({ code }); }
  };
  globalThis.AudioContext = class {
    constructor({ sampleRate }) { assert.equal(sampleRate, 16000); }
    audioWorklet = { addModule() {} };
    resume() {}
    createMediaStreamSource(input) {
      assert.equal(input, stream);
      return { connect(node) { return node; }, disconnect() {} };
    }
    close() { closed = true; }
  };
  globalThis.AudioWorkletNode = class {
    constructor(context, name, { channelCount }) {
      assert.equal(channelCount, 1);
      encoder = this;
    }
    port = { close() {}, postMessage(message) {
      assert.equal(message, "flush");
      this.onmessage({ data: "stop" });
    } };
    connect() {}
    disconnect() {}
  };
  const stt = startConformer(stream, {
    onText: (value) => texts.push(value),
    onStatus: (value) => statuses.push(value),
    onError: (value) => errors.push(value),
  });
  await setImmediate();
  return { stt, sockets, texts, statuses, errors, encoder: () => encoder, closed: () => closed };
}

test("Conformer waits for ready, replaces partials and waits for final after stop", async (t) => {
  const h = await harness(t);
  const [ws] = h.sockets;
  ws.onopen();
  assert.deepEqual(ws.sent, [
    { type: "start", encoding: "pcm_s16le", sample_rate: 16000, channels: 1, eou_silence_ms: 1500 },
  ]);
  assert.equal(h.encoder(), undefined);
  ws.receive({ type: "ready" });
  const silence = new ArrayBuffer(640);
  h.encoder().port.onmessage({ data: silence });
  assert.equal(ws.sent[1], silence);
  ws.receive({ type: "partial", text: "안녕", finalized: false });
  ws.receive({ type: "partial", text: "안녕하세요", finalized: true });
  const done = h.stt.stop();
  assert.equal(done, h.stt.stop());
  assert.deepEqual(ws.sent.slice(2), [{ type: "stop" }]);
  assert.equal(h.closed(), false);
  ws.receive({ type: "final", text: "안녕하세요 반갑습니다", finalized: true });
  await done;
  assert.equal(h.closed(), true);
  assert.deepEqual(h.texts, ["안녕", "안녕하세요", "안녕하세요 반갑습니다"]);
  assert.deepEqual(h.errors, []);
});

test("1013 backs off, stops retrying on user stop and keeps only confirmed text", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const h = await harness(t);
  const [ws] = h.sockets;
  ws.onopen();
  ws.receive({ type: "ready" });
  ws.receive({ type: "partial", text: "확정", finalized: true });
  ws.receive({ type: "partial", text: "확정 임시", finalized: false });
  ws.receive({ type: "error", message: "busy" });
  ws.close(1013);
  assert.equal(h.texts.at(-1), "확정");
  t.mock.timers.tick(999);
  assert.equal(h.sockets.length, 1);
  t.mock.timers.tick(1);
  assert.equal(h.sockets.length, 2);
  h.sockets[1].close(1013);
  await h.stt.stop();
  t.mock.timers.tick(5000);
  assert.equal(h.sockets.length, 2);
  assert.deepEqual(h.errors, []);
});

test("missing final has a bounded wait and rolls back unfinished speech", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const h = await harness(t);
  const [ws] = h.sockets;
  ws.onopen();
  ws.receive({ type: "ready" });
  ws.receive({ type: "partial", text: "안녕", finalized: false });
  const done = h.stt.stop();
  t.mock.timers.tick(3000);
  await done;
  assert.equal(h.texts.at(-1), "");
  assert.equal(h.errors.length, 1);
  assert.equal(h.closed(), true);
});

test("AudioWorklet encodes 20 ms PCM16 LE including silence and flushes the last samples", async (t) => {
  const sent = [];
  let processor;
  globalThis.AudioWorkletProcessor = class {
    port = { postMessage(value) { sent.push(structuredClone(value)); } };
  };
  globalThis.registerProcessor = (name, Processor) => { processor = new Processor(); };
  t.after(() => {
    delete globalThis.AudioWorkletProcessor;
    delete globalThis.registerProcessor;
  });
  await import("../app/static/conformer-worklet.js");
  processor.process([[Float32Array.of(-2, 0, 2)]]);
  processor.process([[]], [[new Float32Array(320)]]);
  assert.equal(sent[0].byteLength, 640);
  assert.deepEqual([...new Uint8Array(sent[0], 0, 6)], [0, 128, 0, 0, 255, 127]);
  processor.port.onmessage({ data: "flush" });
  assert.deepEqual([...new Uint8Array(sent[1])], [0, 0, 0, 0, 0, 0]);
  assert.equal(sent[2], "stop");
  assert.equal(processor.process([[]]), false);
});
