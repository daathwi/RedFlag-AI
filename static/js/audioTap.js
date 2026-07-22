// AudioTapService — host-side only.
//
// Mixes the local mic stream and the remote (incoming) call stream into a
// single mono signal via the Web Audio API, captures raw PCM with a
// ScriptProcessorNode, downsamples to 16 kHz Int16 (the format Gemini Live
// expects for realtime audio input), and emits ~2.5 s chunks.
//
// ScriptProcessorNode is deprecated but is the simplest correct option for a
// demo and works in all major browsers without shipping a worklet file.

const TARGET_SAMPLE_RATE = 16000;
const CHUNK_SECONDS = 1.0; // shorter chunks = faster transcript updates
const SILENCE_RMS = 0.008;

export class AudioTapService {
  /**
   * @param {(pcm16Chunk: ArrayBuffer) => void} onChunk called with raw PCM16
   *   mono @ 16 kHz, roughly every CHUNK_SECONDS.
   */
  constructor(onChunk) {
    this.onChunk = onChunk;
    this.ctx = null;
    this.processor = null;
    this.sources = [];
    this._buffers = [];
    this._bufferedSamples = 0;
    this.running = false;
  }

  _ensureContext() {
    if (!this.ctx) {
      this.ctx = new (window.AudioContext || window.webkitAudioContext)();
      // Silent sink: the processor needs a destination to run, but we must
      // not play the mix back to the user.
      this._sink = this.ctx.createGain();
      this._sink.gain.value = 0;
      this._sink.connect(this.ctx.destination);

      this.processor = this.ctx.createScriptProcessor(4096, 1, 1);
      this.processor.onaudioprocess = (e) => this._onAudio(e);
      this.processor.connect(this._sink);
    }
    if (this.ctx.state === "suspended") this.ctx.resume();
    return this.ctx;
  }

  /** Tap both sides of a live call. Either stream may be added later. */
  addStream(mediaStream) {
    if (!mediaStream || mediaStream.getAudioTracks().length === 0) return;
    const ctx = this._ensureContext();
    const src = ctx.createMediaStreamSource(mediaStream);
    src.connect(this.processor);
    this.sources.push(src);
  }

  /**
   * Demo mode: decode an audio file (e.g. /static/demo-scam-call.mp3) and
   * play it through the exact same capture pipeline. Also plays it audibly
   * so the demo recording has sound. Resolves when playback finishes.
   */
  async playFileThroughTap(arrayBuffer) {
    const ctx = this._ensureContext();
    const decoded = await ctx.decodeAudioData(arrayBuffer);
    const src = ctx.createBufferSource();
    src.buffer = decoded;
    src.connect(this.processor); // into the AI tap
    src.connect(ctx.destination); // audible for the demo
    this.sources.push(src);
    return new Promise((resolve) => {
      src.onended = resolve;
      src.start();
    });
  }

  start() {
    this._ensureContext();
    this.running = true;
  }

  stop() {
    this.running = false;
    this.sources.forEach((s) => {
      try { s.disconnect(); } catch (_) { /* already gone */ }
    });
    this.sources = [];
    this._buffers = [];
    this._bufferedSamples = 0;
    if (this.ctx) {
      this.ctx.close();
      this.ctx = null;
      this.processor = null;
    }
  }

  _onAudio(event) {
    if (!this.running) return;
    // Inputs from all connected sources are summed by Web Audio before they
    // reach the processor, so channel 0 already contains the mixed call.
    const input = event.inputBuffer.getChannelData(0);
    this._buffers.push(new Float32Array(input));
    this._bufferedSamples += input.length;

    const samplesPerChunk = this.ctx.sampleRate * CHUNK_SECONDS;
    if (this._bufferedSamples >= samplesPerChunk) {
      const merged = new Float32Array(this._bufferedSamples);
      let offset = 0;
      for (const b of this._buffers) {
        merged.set(b, offset);
        offset += b.length;
      }
      this._buffers = [];
      this._bufferedSamples = 0;
      const pcm = floatTo16kPcm16(merged, this.ctx.sampleRate);
      if (!_isSilentPcm(pcm)) this.onChunk(pcm);
    }
  }
}

/** Skip near-silent chunks so we don't keep a dead Live socket busy. */
function _isSilentPcm(arrayBuffer) {
  const samples = new Int16Array(arrayBuffer);
  if (!samples.length) return true;
  let sum = 0;
  const step = Math.max(1, Math.floor(samples.length / 256));
  let count = 0;
  for (let i = 0; i < samples.length; i += step) {
    const v = samples[i] / 32768;
    sum += v * v;
    count++;
  }
  return Math.sqrt(sum / count) < SILENCE_RMS;
}

/** Downsample Float32 audio to 16 kHz and encode as little-endian PCM16. */
function floatTo16kPcm16(float32, inputRate) {
  const ratio = inputRate / TARGET_SAMPLE_RATE;
  const outLength = Math.floor(float32.length / ratio);
  const out = new Int16Array(outLength);
  for (let i = 0; i < outLength; i++) {
    // Average over the source window for cheap anti-aliasing.
    const start = Math.floor(i * ratio);
    const end = Math.min(Math.floor((i + 1) * ratio), float32.length);
    let sum = 0;
    for (let j = start; j < end; j++) sum += float32[j];
    const sample = Math.max(-1, Math.min(1, sum / (end - start || 1)));
    out[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
  }
  return out.buffer;
}
