# Corpus Compiler

Build a speech corpus from local recordings or a YouTube video or playlist. The desktop interface lets you isolate vocals, split recordings into clips, transcribe words and phones with models you choose, and export the results to Excel.

## First-time setup on macOS

Open Terminal. You need Git, Python 3.13 with Tk, FFmpeg (including ffprobe), and Deno. If you already have these tools, skip straight to cloning. On a new Mac with [Homebrew](https://brew.sh), install the prerequisites with:

```bash
brew install git python@3.13 python-tk@3.13 ffmpeg deno
```

Clone the project and enter its directory:

```bash
git clone https://github.com/xXalexAdamsXx/Corpus-Compiler.git
cd Corpus-Compiler
```

Create a Python environment for this clone, install the dependencies, and launch the window:

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
source .venv/bin/activate
python3 -m corpus_compiler
```

Keep Terminal open while using the app. The first voice-isolation run downloads the Demucs model weights. For word or phone transcription, download your chosen model bundle separately and select it in the app.

## Launch again

From the cloned project directory, run:

```bash
.venv/bin/python -m corpus_compiler
```

This uses the installed environment directly. If a launch with plain `python3` reports `No module named 'openpyxl'`, try the command above. If the error persists, run `.venv/bin/python -m pip install -r requirements.txt` again.

## Make a corpus

1. Choose a writable **project folder** for the session and generated audio. Paste a YouTube video or playlist URL, or select local audio files.
2. Choose the minimum silence duration. The splitter detects acoustic pauses in the isolated vocals; the default is 600 ms at −40 dB. Review the resulting clips, particularly for singing or overlapping voices.
3. For each desired transcription pass, paste the path or click **Model file…** or **Model folder…**. Use **Test model…** to preview its output on one WAV. Compatible formats include converted faster-whisper, Transformers ASR safetensors bundles, and the Dzongkha MMS ONNX package with its adapter. Keep weights alongside their configuration, tokenizer, vocabulary, and other required assets.
4. The **Language transcription model** predicts words. The **Phonemic transcription model** independently predicts sounds from audio. Choose **IPA** or **X-SAMPA** to match the phone model’s output. The CSV retains the notation produced by the model and identifies it in `pronunciation_status`.
5. Use **Demo** to run individual stages and inspect the files between them. **One-shot** runs all selected stages; an empty model field skips that pass. One-shot finishes by exporting the workbook. Completed stages can be resumed by reopening the same project folder. To compare fresh model outputs, use a new project folder. Already filled CSV cells are preserved.
6. **Open outputs** reveals the corpus. Each recording has a `segments.csv` and a sibling `clips` directory. Relative paths allow them to move together. Save manual edits between transcription passes.

## Excel export

Click **Export Excel workbook** in Demo mode, then **Open workbook**. The compiler writes `Corpus.xlsx` alongside the corpus manifest with one worksheet per recording. Clip links are relative to the workbook. To share playable clips, send the entire corpus folder as a ZIP and extract it before opening the workbook. Re-exporting replaces the workbook using the current CSVs. Keep lasting annotation edits in the CSVs.
