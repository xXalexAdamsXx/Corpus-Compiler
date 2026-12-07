"""Load a researcher-selected speech recognition model from a local directory."""
from pathlib import Path


def inspect_model(value, *, phonemic=False):
    path = Path(value).expanduser()
    selected = path.name if path.is_file() else None
    folder = (path.parent if selected else path).resolve()
    if selected and selected not in {"model.int8.onnx", "model.bin"} and not selected.endswith(".safetensors"):
        raise ValueError("Choose model.int8.onnx, model.bin, or a .safetensors weight file.")
    if selected == "model.int8.onnx" and phonemic:
        raise ValueError("The Dzongkha ONNX model belongs in Language transcription model.")
    if selected in (None, "model.int8.onnx") and value and not phonemic and all((folder / name).is_file() for name in
            ("model.int8.onnx", "model.int8.onnx_data", "adapters/dzo.npz", "vocabs/dzo.txt")):
        return folder, "mms-dzo"
    if selected == "model.int8.onnx":
        raise ValueError("Keep model.int8.onnx_data, adapters/dzo.npz and vocabs/dzo.txt alongside the Dzongkha model.")
    if not value or not folder.is_dir() or not (folder / "config.json").is_file():
        raise ValueError("Select a model folder containing config.json and the model weights.")
    if selected in (None, "model.bin") and (folder / "model.bin").is_file():
        if phonemic:
            raise ValueError("This Whisper adapter produces written text. Choose it for Language transcription. For phone transcription, select a model that outputs IPA or X-SAMPA.")
        if not (folder / "tokenizer.json").is_file():
            raise ValueError("The converted Whisper folder must include tokenizer.json for offline use.")
        return folder, "faster-whisper"
    if list(folder.glob("*.safetensors")):
        return folder, "transformers"
    raise ValueError("Supported folders contain CTranslate2 Whisper model.bin or Hugging Face ASR safetensors weights.")


class LocalRecognizer:
    def __init__(self, folder, runtime, language):
        self.runtime = runtime
        self.language = language or None
        if runtime == "mms-dzo":
            from dzongkha_asr import DzongkhaASR
            self.model = DzongkhaASR(folder)
        elif runtime == "faster-whisper":
            from faster_whisper import WhisperModel
            self.model = WhisperModel(str(folder), device="cpu", compute_type="int8", local_files_only=True)
        else:
            from transformers import (AutoConfig, AutoModelForCTC, AutoModelForSpeechSeq2Seq,
                                      AutoProcessor, pipeline)
            config = AutoConfig.from_pretrained(folder, local_files_only=True)
            loader = AutoModelForSpeechSeq2Seq if config.is_encoder_decoder else AutoModelForCTC
            model = loader.from_pretrained(folder, local_files_only=True, use_safetensors=True)
            processor = AutoProcessor.from_pretrained(folder, local_files_only=True)
            self.model = pipeline("automatic-speech-recognition", model=model,
                                  tokenizer=processor.tokenizer, feature_extractor=processor.feature_extractor,
                                  device=-1)
            self.is_ctc = not config.is_encoder_decoder

    def transcribe(self, clip):
        if self.runtime == "mms-dzo":
            return self.model.transcribe(clip)
        if self.runtime == "faster-whisper":
            segments, _ = self.model.transcribe(str(clip), language=self.language)
            return " ".join(s.text.strip() for s in segments).strip()
        from faster_whisper.audio import decode_audio
        rate = self.model.feature_extractor.sampling_rate
        samples = decode_audio(str(clip), sampling_rate=rate)
        options = {"chunk_length_s": 20} if self.is_ctc else {}
        if self.language and self.model.type == "seq2seq_whisper" and getattr(self.model.model.generation_config, "is_multilingual", False):
            options["generate_kwargs"] = {"language": self.language, "task": "transcribe"}
        return self.model(samples, **options)["text"].strip()
