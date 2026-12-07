"""CPU Dzongkha CTC recognition with the quantized MMS model."""
from itertools import groupby
from pathlib import Path

MODEL = "OpenVoiceOS/mms-1b-all-onnx"
REVISION = "6007394849e9b73c001ed688be99f5b6ad3f464c"


class DzongkhaASR:
    def __init__(self, root=None):
        import numpy as np
        import onnxruntime as ort
        from huggingface_hub import snapshot_download
        files = ["model.int8.onnx", "model.int8.onnx_data", "adapters/dzo.npz", "vocabs/dzo.txt"]
        options = dict(repo_id=MODEL, revision=REVISION, allow_patterns=files)
        from huggingface_hub.errors import LocalEntryNotFoundError
        if root is None:
            try:
                root = Path(snapshot_download(**options, local_files_only=True))
            except LocalEntryNotFoundError:
                root = None
            if root is None or any(not (root / f).exists() for f in files):
                root = Path(snapshot_download(**options))
        self.session = ort.InferenceSession(str(root / files[0]), providers=["CPUExecutionProvider"])
        with np.load(root / files[2]) as archive:
            self.adapter = {a.name: archive[a.name] for a in self.session.get_inputs() if a.name in archive}
        self.tokens = {int(i): t for t, i in (line.rsplit(" ", 1) for line in
                      (root / files[3]).read_text().splitlines())}

    def transcribe(self, path):
        import numpy as np
        from faster_whisper.audio import decode_audio
        samples = decode_audio(str(path), sampling_rate=16000)
        parts = []
        for start in range(0, len(samples), 320000):
            chunk = samples[start:start+320000]
            if len(chunk) < 400:
                continue
            audio = (chunk - chunk.mean()) / np.sqrt(chunk.var() + 1e-7)
            inputs = dict(self.adapter, input_values=audio[None, :],
                          input_lengths=np.array([len(chunk)], dtype=np.int64))
            logits = self.session.run(None, inputs)[0][0, :, :len(self.tokens)]
            parts.extend(self.tokens[i] for i, _ in groupby(logits.argmax(axis=-1)) if i >= 4)
        return "".join(parts)
