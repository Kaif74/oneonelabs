# Bundled model assets

`silero_vad.onnx` is the Silero VAD v5 ONNX model, used locally to detect
end-of-speech and accelerate the Deepgram turn handoff.

- Source: https://github.com/snakers4/silero-vad (`src/silero_vad/data/silero_vad.onnx`)
- License: [MIT](SILERO-LICENSE.txt)
- Runs on CPU through `onnxruntime` (no torch dependency).

Operators can point `ONEONE_SILERO_VAD_MODEL_PATH` at a different copy, or disable
local VAD with `ONEONE_SILERO_VAD_ENABLED=false` to rely on Deepgram endpointing.
