/**
 * Microphone capture for live voice: Float32 audio in, 16-bit PCM frames out.
 *
 * Runs on the audio thread, so a busy React render cannot stall capture and
 * drop frames. The frame size is set by the server (80 ms, the chunk size
 * Deepgram recommends for Flux) and arrives as `processorOptions.frameBytes`.
 */
class JarvisFrameProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const frameBytes = (options.processorOptions || {}).frameBytes || 2560;
    this.frameSamples = frameBytes / 2;
    this.frame = new Int16Array(this.frameSamples);
    this.filled = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel) return true;

    for (let i = 0; i < channel.length; i += 1) {
      // Clamp first: values outside -1..1 would wrap and sound like clicks.
      const sample = Math.max(-1, Math.min(1, channel[i]));
      this.frame[this.filled] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
      this.filled += 1;

      if (this.filled === this.frameSamples) {
        // slice() copies: posting the live buffer would hand away the one we
        // are still writing into.
        this.port.postMessage(this.frame.slice());
        this.filled = 0;
      }
    }
    return true;
  }
}

registerProcessor("jarvis-frame-processor", JarvisFrameProcessor);
