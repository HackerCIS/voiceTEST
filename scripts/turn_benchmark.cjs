// Replay ONLY reviewed, approved WAV snippets through the existing browser lab.
// Usage: node scripts/turn_benchmark.cjs plan.json output-dir [mode...]
// The plan contains { url, trials: [{id, wav, kind, ...}] }. A trial may contain a
// "prompt" to trigger an answer and overlapMs to inject speech during that answer.
// leadMs and tailMs mark non-speech padding. Use freshSession for isolation.
// Explicit quickInterrupt true/false adds a post-gain playback tap for mode 02.
// sohriInput (epd, conformer, barge_in) picks the mode 09 input, checked on session.created.
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

function installMeter(measurePlayback) {
  const ctx = new AudioContext({ sampleRate: 48000 });
  const destination = ctx.createMediaStreamDestination();
  destination.channelCount = 1;
  // Maintain an open, real-time mic during pauses, without using a physical device.
  const noise = ctx.createBuffer(1, ctx.sampleRate, ctx.sampleRate);
  const values = noise.getChannelData(0);
  for (let i = 0; i < values.length; i++) values[i] = (Math.random() - 0.5) * 0.001;
  const background = ctx.createBufferSource();
  background.buffer = noise;
  background.loop = true;
  background.connect(destination);
  background.start();
  navigator.mediaDevices.getUserMedia = async () => {
    await ctx.resume();
    return destination.stream.clone();
  };

  const frames = [], playbackFrames = [], events = [], messages = [];
  const now = () => Math.round(ctx.currentTime * 1000);
  const mark = (type, value) => events.push([now(), type, value]);
  window.addEventListener("voice-turn", e => mark("voice." + e.detail));
  // Input and output share a sample clock. No remote audio is recorded.
  const meterCode = `
    class Meter extends AudioWorkletProcessor {
      process(inputs) {
        const x = inputs[0][0];
        if (x) {
          let sum = 0;
          for (const v of x) sum += v*v;
          if (sum/x.length > 0.00003162) this.port.postMessage(Math.round(currentTime*1000));
        }
        return true;
      }
    }
    registerProcessor("meter", Meter);
  `;
  const meterReady = ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([meterCode], { type: 'text/javascript' })));
  if (measurePlayback) {
    // Use a single sample clock for the replay, the inbound track and the
    // actual post-gain output. Neither tap forwards audio to the speakers.
    const NativeContext = window.AudioContext;
    window.AudioContext = new Proxy(NativeContext, {
      construct(target, args) {
        if (args[0]?.sampleRate === 48000) return ctx;
        return Reflect.construct(target, args);
      },
    });
    const connect = AudioNode.prototype.connect;
    AudioNode.prototype.connect = function (...args) {
      if (this instanceof GainNode && this.context === ctx && args[0] === ctx.destination) {
        meterReady.then(() => {
          const tap = new AudioWorkletNode(ctx, 'meter');
          tap.port.onmessage = ({data}) => playbackFrames.push(data);
          connect.call(this, tap).connect(ctx.destination);
        });
      }
      return connect.apply(this,args);
    };
  }
  const original = RTCPeerConnection.prototype.setRemoteDescription;
  const attached = new WeakSet();
  RTCPeerConnection.prototype.setRemoteDescription = function (...args) {
    if (!attached.has(this)) {
      attached.add(this);
      this.addEventListener('track', async ({ track }) => {
        if (track.kind !== 'audio') return;
        await meterReady;
        const tap = new AudioWorkletNode(ctx, 'meter');
        tap.port.onmessage = ({ data }) => frames.push(data);
        ctx.createMediaStreamSource(new MediaStream([track])).connect(tap).connect(ctx.destination);
        mark('track');
      });
    }
    return original.apply(this, args);
  };
  const originalDC = RTCPeerConnection.prototype.createDataChannel;
  RTCPeerConnection.prototype.createDataChannel = function (...args) {
    const channel = originalDC.apply(this, args);
    if (args[0] === 'oai-events') channel.addEventListener('message', ({data}) => {
      let e;
      try { e = JSON.parse(data); } catch { return; }
      if (e.type === "session.created") {
        const input = e.session.audio?.input;
        window.bench.vad = input?.turn_detection;
        window.bench.model = e.session.model;
        window.bench.reasoningEffort = e.session.reasoning?.effort;
        window.bench.sohri = e.session.sohri;
      }
      if (e.type === "session.updated") mark(e.type, e.session.audio?.input?.turn_detection);
      if (['input_audio_buffer.speech_started', 'input_audio_buffer.speech_stopped',
        'conversation.item.input_audio_transcription.completed', 'response.created',
        'response.done','sohri.tts_stream_start','sohri.tts_stream_end','sohri.tts_stream_aborted',
        'output_audio_buffer.started','output_audio_buffer.stopped','output_audio_buffer.cleared',
        'sohri.speech_candidate','sohri.dialog_complete','error'].includes(e.type)) {
        mark(e.type, e.response?.status || e.duration_ms || e.error?.code);
      }
    });
    return channel;
  };
  document.addEventListener('DOMContentLoaded', () => {
    const watch = (id, fn) => new MutationObserver(fn).observe(document.querySelector(id), { childList: true });
    watch('#mode-badge', () => mark('badge', document.querySelector('#mode-badge').textContent));
    const add = node => messages.push([now(), node.classList.contains('user')?'user':'agent', node.querySelector('p').textContent]);
    // A live caption counts once, when its final transcript replaces the partials.
    new MutationObserver((changes) => {
      for (const { type, target, addedNodes, oldValue } of changes) {
        if (type === 'childList') {
          for (const node of addedNodes) if (node.matches?.('.message:not(.partial)')) add(node);
        } else if (/\bpartial\b/.test(oldValue) && target.matches('.message:not(.partial)')) add(target);
      }
    }).observe(document.querySelector('#transcript'), {
      childList: true, subtree: true, attributes: true, attributeFilter: ['class'], attributeOldValue: true,
    });
  });
  window.bench = {
    frames, playbackFrames, events, messages, now,
    async prepare(wav) {
      await ctx.resume();
      const raw = Uint8Array.from(atob(wav), ch => ch.charCodeAt(0));
      this.clip = await ctx.decodeAudioData(raw.buffer);
    },
    play() {
      const source = ctx.createBufferSource();
      source.buffer = this.clip;
      source.connect(destination);
      const start = ctx.currentTime + 0.05;
      source.start(start);
      return [Math.round(start*1000), Math.round((start + this.clip.duration)*1000)];
    },
    // Require 12 active quanta in 70 ms, not a single transient.
    onset(after) {
      const from = frames.findIndex(x => x >= after);
      if (from < 0) return null;
      for (let i = from; i+11 < frames.length; i++) if (frames[i+11]-frames[i] <= 70) return frames[i];
      return null;
    },
    idle() {
      return !document.querySelector('#send-button').disabled && now() - (frames.at(-1) ?? 0) > 620;
    },
  };
}

async function run(mode, plan, inputDir, outDir, browser) {
  const page = await browser.newPage();
  const debug = (msg) => console.log(mode, msg);
  page.on('pageerror', e=>debug(e.name));
  page.on('response', r=>{ if (r.status()>=400) debug(`HTTP ${r.status()} ${new URL(r.url()).hostname}`); });
  const wait = async (fn, arg, timeout) => {
    try { await page.waitForFunction(fn, arg, {timeout, polling:30}); return true; }
    catch (error) { if (error.name !== 'TimeoutError') throw error; return false; }
  };
  try {
    const measurePlayback = mode === "openai_realtime" && typeof plan.quickInterrupt === "boolean";
    await page.addInitScript(installMeter, measurePlayback);
    await page.goto(plan.url + '/#' + mode);
    await page.locator('#start-button:enabled').waitFor({timeout:7000});
    if (mode === 'openai_realtime' && plan.openaiProfile)
      await page.locator('#openai-profile').selectOption(plan.openaiProfile);
    if (measurePlayback) {
      await page.locator('#openai-quick').setChecked(plan.quickInterrupt);
      if (await page.locator('#openai-quick').isChecked() !== plan.quickInterrupt)
        throw new Error('Unexpected interruption profile');
    }
    if (mode === 'sohri' && plan.sohriEndSilence != null) {
      await page.locator('#sohri-settings summary').click();
      await page.locator('#sohri-silence').fill(String(plan.sohriEndSilence));
    }
    if (mode === 'sohri' && plan.sohriInput) await page.locator('#sohri-input').selectOption(plan.sohriInput);
    await page.locator('#start-button').click();
    const connected = await wait(()=>document.querySelector('#status-dot').dataset.state==='connected' ||
      document.querySelector('#error-message').textContent, null, 28000);
    const status = await page.locator('#status-text').textContent();
    if (!connected || status !== '연결됨') throw new Error(status);
    const ready = await wait(()=>bench.idle() && bench.onset(0)!==null, null, 25000);
    debug({ready, frames:await page.evaluate(()=>bench.frames.length), status});
    if (!ready) throw new Error('No completed greeting');
    if (measurePlayback && !await page.evaluate(() => bench.playbackFrames.length > 12))
      throw new Error('No audio on the post-gain output');
    const session = await page.evaluate(() => ({vad:bench.vad, model:bench.model, reasoningEffort:bench.reasoningEffort}));
    if (mode === 'openai_realtime' && plan.openaiProfile) {
      const manual = plan.openaiProfile.startsWith('adaptive');
      const vad = session.vad;
      const expected = plan.openaiProfile.replace(/^adaptive_?/, '') || 'auto';
      debug(vad);
      const matches = expected === 'server'
        ? vad?.type === 'server_vad' && vad.silence_duration_ms === 120 && vad.threshold === 0.45 && vad.prefix_padding_ms === 300
        : vad?.type === 'semantic_vad' && (expected === 'auto'
            ? ['auto','medium'].includes(vad.eagerness) : vad.eagerness === expected);
      if (!matches || vad.create_response !== !manual || vad.interrupt_response !== !manual)
        throw new Error('Unexpected server VAD configuration');
    }
    if (mode === 'sohri' && plan.sohriInput) {
      const got = await page.evaluate(() => bench.sohri) || {};
      const conformer = plan.sohriInput !== 'epd';
      if ((got.speechInput === 'conformer') !== conformer || Boolean(got.bargeInEnabled) !== (plan.sohriInput === 'barge_in'))
        throw new Error('MAGO did not apply ' + plan.sohriInput);
    }
    for (const trial of plan.trials) {
      if (!(await wait(()=>bench.idle(), null, 18000))) throw new Error('Session no longer ready');
      const wav = fs.readFileSync(path.resolve(inputDir,trial.wav)).toString('base64');
      await page.evaluate(w=>bench.prepare(w),wav);
      const mark = await page.evaluate(()=>bench.now());
      let trigger;
      if (trial.prompt) {
        await page.locator('#message-input').fill(trial.prompt);
        await page.locator('#send-button').click({timeout:4000});
        const talking = await wait((args)=>{
          const t=bench.onset(args.mark);
          return t!==null && bench.now()>=t+args.delay && bench.now()-bench.frames.at(-1)<90;
        }, {mark,delay:trial.overlapMs||600}, 13000);
        if (!talking) { debug(trial.id+' no overlap window'); continue; }
        trigger = await page.evaluate(t=>bench.onset(t),mark);
      }
      const [start,end] = await page.evaluate(()=>bench.play());
      const inputEnd=end-(trial.tailMs || 0);
      const inputStart=start+(trial.leadMs || 0);
      await wait(t=>bench.now()>t,end,Math.max(end-start+3000,6000));
      if (!trial.prompt) await wait(t=>bench.onset(t)!==null,start,10500);
      await wait(t=>bench.now()>t && bench.idle(),end+(trial.prompt?8000:1500),22500);
      if (trial.kind === 'backchannel' && mode === 'openai_realtime') {
        // The WebRTC stop event may trail the last audible frame by several hundred ms.
        await wait(t => bench.now() > t, await page.evaluate(()=>bench.now()+650), 1800);
      }
      const result = await page.evaluate(mark=>({
        frames:bench.frames.filter(t=>t>=mark), events:bench.events.filter(e=>e[0]>=mark),
        messages:bench.messages.filter(e=>e[0]>=mark),until:bench.now(),
        error:document.querySelector('#error-message').textContent,
      }), mark);
      const { id, kind } = trial;
      const row = {mode,id,kind,mark,trigger,start,end,inputStart,inputEnd,...result};
      if (mode === 'openai_realtime') Object.assign(row,session,{profile:plan.openaiProfile});
      if (measurePlayback) {
        row.quickInterrupt = plan.quickInterrupt;
        row.playbackFrames = await page.evaluate(mark=>bench.playbackFrames.filter(t=>t>=mark),mark);
      }
      if (mode === 'sohri') Object.assign(row, {endSilence: plan.sohriEndSilence ?? 1.5, sohriInput: plan.sohriInput});
      fs.writeFileSync(path.join(outDir,mode+'-'+id+'.json'),JSON.stringify(row), {mode:0o600,flag:'wx'});
      debug([id, result.frames.length, result.messages.map(m=>m[1]), Math.round(result.until-inputEnd)]);
    }
  } catch (error) {
    const detail=await page.locator('#error-message').textContent({timeout:2000}).catch(()=>'');
    debug([error.message.slice(0,110),detail.slice(0,160).replace(/https?:\S+/g,'[endpoint]')]);
    process.exitCode=1;
  } finally {
    await page.locator('#stop-button:enabled').click({timeout:800}).catch(()=>{});
    await page.close();
  }
}

async function main() {
  const [input, outDir, ...modes] = process.argv.slice(2);
  const plan = JSON.parse(fs.readFileSync(input,'utf8'));
  if (!['127.0.0.1','localhost'].includes(new URL(plan.url).hostname)) throw new Error('Use a local Voice Lab server');
  if (!modes.length || modes.some(m=>!['openai_realtime','elevenlabs','hybrid','sohri'].includes(m)))
    throw new Error('Choose browser WebRTC modes only');
  if (!plan.trials?.length || plan.trials.some(t=>!/^[A-Za-z0-9_]+$/.test(t.id) || !t.wav))
    throw new Error('Give each reviewed WAV a unique alphanumeric trial id');
  fs.mkdirSync(outDir,{recursive:true,mode:0o700});
  const browser = await chromium.launch({channel:'chrome', headless:true, args:[
    '--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--mute-audio',
    '--disable-background-timer-throttling','--disable-renderer-backgrounding','--autoplay-policy=no-user-gesture-required',
  ]});
  try {
    await Promise.all(modes.map(async mode => {
      const pending = plan.trials.filter(t=>!fs.existsSync(path.join(outDir,mode+'-'+t.id+'.json')));
      const batches = plan.freshSession ? pending.map(t=>[t]) : [pending];
      for (const trials of batches) if (trials.length)
        await run(mode,{...plan, trials},path.dirname(input),outDir,browser);
    }));
  }
  finally { await browser.close(); }
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
