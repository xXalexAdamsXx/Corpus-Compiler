import csv
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from pipeline import CorpusBuilder, asset, read_json, transcribe


class AnnotationTest(unittest.TestCase):
    def test_phone_notations_and_manual_text(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            clip = work / "sample.wav"
            with wave.open(str(clip), "wb") as handle:
                handle.setparams((1, 2, 16000, 0, "NONE", ""))
                handle.writeframes(b"\x00\x30" * 16000)
            corpus = work / "corpus"
            m = CorpusBuilder().build([asset(clip, "sample", "id")], corpus)
            table = corpus / m["recordings"][0]["csv"]
            with patch("pipeline.inspect_model", return_value=(work, "test")), patch("pipeline.LocalRecognizer") as load:
                for notation, raw in [("IPA", "ʃ  ã˥"), ("X-SAMPA", "S  a~ T\\")]:
                    load.return_value.transcribe.return_value = raw
                    self.assertEqual(transcribe(corpus, "phone", work, phone_format=notation, overwrite=True), [])
                    with table.open(newline="") as handle:
                        row = next(csv.DictReader(handle))
                    self.assertEqual(row["phone_transcription"], raw)
                    self.assertEqual(row["language_transcription"], "*NONE*")
                    record = read_json(table.parent/"predictions.json", {})[row["segment_id"]]
                    self.assertEqual(record["phone"]["notation"], notation)
                load.return_value.transcribe.return_value = "first transcription"
                transcribe(table, "language", work)
                load.return_value.transcribe.return_value = "replacement"
                transcribe(table, "language", work)
                with table.open(newline="") as handle:
                    row = next(csv.DictReader(handle))
                self.assertEqual(row["language_transcription"], "first transcription")
                self.assertEqual(row["phone_transcription"], raw)
