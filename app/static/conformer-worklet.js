// Web Audio resamples and mixes the mic to mono at 16 kHz. The output stays silent.
class ConformerPCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.block = new DataView(new ArrayBuffer(640)); // 20 ms of PCM16
    this.offset = 0;
    this.stopped = false;
    this.port.onmessage = () => {
      this.stopped = true;
      if (this.offset) this.port.postMessage(this.block.buffer.slice(0, this.offset));
      this.port.postMessage("stop");
    };
  }

  process(inputs, outputs) {
    if (this.stopped) return false;
    // Keep sending silence even if the mic has no active channels.
    const samples = inputs[0][0] ?? outputs[0][0];
    for (const sample of samples) {
      const value = Math.max(-1, Math.min(1, sample));
      this.block.setInt16(this.offset, Math.round(value * (value < 0 ? 32768 : 32767)), true);
      this.offset += 2;
      if (this.offset === this.block.byteLength) {
        this.port.postMessage(this.block.buffer);
        this.offset = 0;
      }
    }
    return true;
  }
}

registerProcessor("conformer-pcm", ConformerPCM);
