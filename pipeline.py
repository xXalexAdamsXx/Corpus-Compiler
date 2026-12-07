"""Local stages for the Corpus Compiler prototype. All output belongs to a project."""
import csv
import hashlib
import fcntl
import io
import json
import re
import shutil
import tempfile
from pathlib import Path

from audio_utils import _digest, _duration, _run, _safe_title, _write_json, _normalize_link, _slice
from local_asr import inspect_model, LocalRecognizer

COLUMNS = ["segment_id", "source_url", "start_seconds", "end_seconds",
           "language_transcription", "phone_transcription", "audio_slice_path",
           "transcription_source", "pronunciation_status"]
EMPTY = "*NONE*"


def read_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def asset(path, title, source_id, url=""):
    return dict(path=str(path.resolve()), title=title, id=source_id, url=url)




def counted(items, total, unit, on_count, offset=0):
    """Advance after the caller finishes each item, including a cache hit or handled error."""
    if on_count:
        on_count(offset, total, unit)
    for n, item in enumerate(items, offset + 1):
        yield item
        if on_count:
            on_count(n, total, unit)


def _save_original(project, title, identity, legacy_id, write_wav):
    """Choose a stable flat filename and publish the WAV after conversion succeeds."""
    folder = project / "originals"
    folder.mkdir(parents=True, exist_ok=True)
    name = _safe_title(title)
    index_path = folder / ".sources.json"
    with (folder / ".sources.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        index = read_json(index_path, {})
        number = 1
        while True:
            suffix = ".wav" if number == 1 else f" ({number}).wav"
            stem = name.encode()[:255 - len(suffix)].decode(errors="ignore")
            wav = folder / (stem + suffix)
            owner = index.get(wav.name.casefold())
            if owner == identity or (owner is None and not wav.exists()):
                break
            number += 1
        if owner == identity and wav.is_file():
            return wav
        if owner is None:
            index[wav.name.casefold()] = identity
            _write_json(index_path, index)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            partial = Path(tmp) / "source.wav"
            old_name = name + "-" + legacy_id
            legacy = project / "Originals" / old_name / "source.wav"
            if len(old_name.encode()) <= 255 and legacy.is_file():
                shutil.copyfile(legacy, partial)
            else:
                write_wav(partial)
            partial.replace(wav)
        return wav


def import_audio(paths, project, progress=print, *, on_count=None):
    assets = []
    paths = list(dict.fromkeys(map(Path, paths)))
    for path in counted(paths, len(paths), "files", on_count):
        progress("Importing " + path.name)
        key = _digest(path)
        def convert(partial):
            _run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", path, "-vn",
                  "-c:a", "pcm_s16le", partial])

        wav = _save_original(project, path.stem, "local:" + key, key[:10], convert)
        assets.append(asset(wav, path.stem, key[:16]))
    return assets


class YtDownloader:
    def download(self, url, project, progress=print, *, on_count=None):
        progress("Loading YouTube downloader")
        import yt_dlp
        link, kind = _normalize_link(url)
        options = dict(quiet=True, noprogress=True, socket_timeout=20, retries=2)

        if shutil.which("deno"):
            options["js_runtimes"] = {"deno": {"path": shutil.which("deno")}}
        links = [link]
        errors = []
        if kind == "playlist":
            links = []
            progress("Retrieving the list of videos from YouTube")
            with yt_dlp.YoutubeDL(dict(options, extract_flat="in_playlist", ignoreerrors=True)) as client:
                listing = client.extract_info(link, download=False)
            if not listing:
                raise ValueError("YouTube did not return a playlist.")
            for i, entry in enumerate(listing["entries"], 1):
                video_id = (entry or {}).get("id", "")
                if re.fullmatch(r"[\w-]{11}", video_id):
                    links.append("https://www.youtube.com/watch?v=" + video_id)
                else:
                    errors.append(f"Playlist item {i} unavailable")
        results = []
        links = list(dict.fromkeys(links))
        unavailable = len(errors)
        for link in counted(links, len(links) + unavailable, "videos", on_count, unavailable):
            progress("Downloading " + link)
            try:
                with yt_dlp.YoutubeDL(dict(options, noplaylist=True)) as client:
                    info = client.extract_info(link, download=False)
                def download_wav(partial):
                    opts = dict(options, noplaylist=True, format="bestaudio/best",
                                outtmpl=str(partial.with_suffix(".%(ext)s")),
                                postprocessors=[dict(key="FFmpegExtractAudio", preferredcodec="wav")])
                    with yt_dlp.YoutubeDL(opts) as client:
                        client.extract_info(link, download=True)

                wav = _save_original(project, info["title"], "youtube:" + info["id"],
                                     info["id"], download_wav)
                results.append(asset(wav, info["title"], info["id"], link))
            except Exception as exc:
                errors.append(f"{link}: {exc}")
        if not results:
            raise ValueError("\n".join(errors) or "No available recordings.")
        return results, errors


class VoiceIsolator:
    def isolate(self, sources, project, progress=print, *, on_count=None):
        result = []
        sources = list(sources)
        folder = project / "vocals"
        folder.mkdir(parents=True, exist_ok=True)
        index_path = folder / ".sources.json"
        index = read_json(index_path, {})
        for source in counted(sources, len(sources), "recordings", on_count):
            progress("Isolating " + source["title"])
            path = Path(source["path"])
            fingerprint = _digest(path)
            title = _safe_title(source["title"])
            number = 1
            while True:
                prefix = "" if number == 1 else f" ({number})"
                suffix = prefix + "-voice-isolation.wav"
                stem = title.encode()[:255 - len(suffix)].decode(errors="ignore")
                wav = folder / (stem + suffix)
                owner = index.get(wav.name.casefold(), {})
                if owner.get("id") == source["id"] or (not owner and not wav.exists()):
                    break
                number += 1
            if not wav.is_file() or owner.get("digest") != fingerprint:
                legacy = project / "Vocals" / source["id"]
                short = fingerprint[:16]
                old_suffix = "-voice-isolated.wav"
                old_title = title.encode()[:255 - len(old_suffix)].decode(errors="ignore")
                candidates = (legacy / short / (old_title + old_suffix), legacy / (short + ".wav"))
                cached = next((file for file in candidates if file.is_file()), None)
                with tempfile.TemporaryDirectory(dir=folder) as tmp:
                    working = Path(tmp) / "working.wav"
                    if cached:
                        shutil.copyfile(cached, working)
                    else:
                        from demucs.separate import main
                        try:
                            main(["--two-stems", "vocals", "-d", "cpu", "-n", "htdemucs", "-o", tmp, str(path)])
                        except SystemExit as exc:
                            raise RuntimeError(f"Demucs exited ({exc.code}).") from exc
                        isolated = Path(tmp) / "htdemucs" / path.stem / "vocals.wav"
                        _run(["ffmpeg", "-v", "error", "-y", "-i", isolated, "-af",
                              f"apad,atrim=duration={_duration(path)}", "-c:a", "pcm_s16le", working])
                    working.replace(wav)
                index[wav.name.casefold()] = {"id": source["id"], "digest": fingerprint}
                _write_json(index_path, index)
            result.append(dict(source, path=str(wav), original=str(path)))
        return result


def intervals(wav, pause_ms):
    """Use acoustic silence in isolated vocals. Keep a final phrase up to EOF."""
    import subprocess
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(wav),
                        "-af", f"silencedetect=noise=-40dB:d={pause_ms / 1000}", "-f", "null", "-"],
                       capture_output=True, text=True, check=True)
    cursor = 0.
    end = _duration(wav)
    spans = []
    for event, value in re.findall(r"silence_(start|end):\s*([0-9.eE+-]+)", p.stderr):
        t = min(end, max(0., float(value)))
        if event == "start":
            if t - cursor > .001:
                spans.append((cursor, t))
            cursor = end
        else:
            cursor = t
    if end - cursor > .001:
        spans.append((cursor, end))
    return spans


def save_csv(path, fields, rows):
    temporary = path.with_suffix(".partial.csv")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


class CorpusBuilder:
    def build(self, sources, corpus, pause_ms=600, progress=print, *, on_count=None):
        if pause_ms < 1 or not sources:
            raise ValueError("Select recordings and a positive minimum silence duration.")
        corpus.mkdir(parents=True, exist_ok=True)
        manifest = read_json(corpus / "manifest.json", {"recordings": []})
        sources = list(sources)
        for source in counted(sources, len(sources), "recordings", on_count):
            progress("Splitting " + source["title"])
            wav = Path(source["path"])
            key = f'{source["id"]}-{_digest(wav)[:12]}-{pause_ms}'
            if any(r["key"] == key for r in manifest["recordings"]):
                continue
            folder = corpus / (_safe_title(source["title"]) + "-" + key)
            clips = folder / "clips"
            clips.mkdir(parents=True, exist_ok=True)
            rows = []
            for i, (start, end) in enumerate(intervals(wav, pause_ms)):
                clip = clips / f"segment-{i:05}.wav"
                start, end = _slice(wav, start, end, clip)
                rows.append(dict(zip(COLUMNS, [f"{key}:{i}", source["url"], start, end,
                                    EMPTY, EMPTY, clip.relative_to(folder).as_posix(), EMPTY, ""])))
            for name, original in [("audio.wav", wav), ("original.wav", source.get("original"))]:
                if original:
                    shutil.copyfile(original, folder / name)
            save_csv(folder / "segments.csv", COLUMNS, rows)
            manifest["recordings"].append(dict(key=key, title=source["title"], segments=len(rows),
                       csv=str((folder / "segments.csv").relative_to(corpus))))
            _write_json(corpus / "manifest.json", manifest)
        return manifest


def pending(value):
    return value.strip() in {"", EMPTY, "** NOT TRANSCRIBED **"}



def sync_annotation_progress(corpus, state):
    """Restore independent completion indicators from the saved annotations."""
    manifest = read_json(corpus / "manifest.json", {})
    filled = {3: 0, 4: 0}
    total = 0
    for recording in manifest.get("recordings", []):
        with (corpus / recording["csv"]).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                total += 1
                phone = row.get("phone_transcription", row.get("x_sampa_transcription"))
                for stage, value in ((3, phone), (4, row.get("language_transcription"))):
                    if value and not pending(value):
                        filled[stage] += 1
    done = state.setdefault("done", [])
    counts = state.setdefault("counts", {})
    for stage, count in filled.items():
        counts[str(stage)] = (count, total, "segments")
        if total and count == total:
            if stage not in done:
                done.append(stage)
        elif stage in done:
            done.remove(stage)


def transcribe(corpus, role, model_path, language="", phone_format="IPA",
               progress=print, on_count=None, overwrite=False):
    """Fill one annotation column from audio and preserve existing researcher edits."""
    if role not in ("phone", "language") or phone_format not in ("IPA", "X-SAMPA"):
        raise ValueError("Choose a transcription role and a supported phone notation.")
    folder, runtime = inspect_model(model_path, phonemic=role == "phone")
    corpus = Path(corpus)
    tables = [corpus] if corpus.is_file() else [
        corpus / item["csv"] for item in read_json(corpus/"manifest.json", {})["recordings"]]
    total = 0
    for table in tables:
        with table.open(encoding="utf-8-sig", newline="") as f:
            total += sum(1 for _ in csv.DictReader(f))
    errors, offset = [], 0
    model = None
    for table in tables:
        with table.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(f"Another transcription pass is writing {table}") from exc
            provenance_path = table.parent / "predictions.json"
            provenance = read_json(provenance_path, {})
            raw = table.read_bytes()
            expected = hashlib.sha256(raw).hexdigest()
            reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
            fields = reader.fieldnames or []
            rows = list(reader)
            if "x_sampa_transcription" in fields and "phone_transcription" not in fields:
                fields = ["phone_transcription" if k=="x_sampa_transcription" else k for k in fields]
                for row in rows:
                    row["phone_transcription"] = row.pop("x_sampa_transcription")
                    if not pending(row["phone_transcription"]):
                        row["pronunciation_status"] += " (X-SAMPA)"
            if not set(COLUMNS).issubset(fields) or len({r["segment_id"] for r in rows}) != len(rows):
                raise ValueError(f"Invalid columns or duplicate segment IDs in {table}")
            column = role + "_transcription"
            for row in counted(rows, total, "segments", on_count, offset):
                progress(f'{role}: {row["segment_id"]}')
                if not overwrite and not pending(row[column]):
                    continue
                if model is None:
                    model = LocalRecognizer(folder, runtime, language)
                try:
                    clip = (table.parent / row["audio_slice_path"]).resolve()
                    if not clip.is_relative_to(table.parent.resolve()) or not clip.is_file():
                        raise ValueError("Missing or invalid clip path")
                    text = model.transcribe(clip)
                    if not text.strip():
                        raise ValueError("Model returned empty output")
                except Exception as exc:
                    errors.append(f'{row["segment_id"]}: {exc}')
                    continue
                row[column] = text
                if role == "phone":
                    row["pronunciation_status"] = f"predicted_from_audio ({phone_format}; {folder.name})"
                else:
                    row["transcription_source"] = f"{runtime}:{folder.name}"
                if _digest(table) != expected:
                    raise RuntimeError(f"CSV edited during transcription: {table}")
                record = provenance.setdefault(row["segment_id"], {})
                record[role] = {"model": folder.name, "runtime": runtime, "clip_sha256": _digest(clip)}
                if role == "phone":
                    record[role]["notation"] = phone_format
                _write_json(provenance_path, provenance)
                save_csv(table, fields, rows)
                expected = _digest(table)
        offset += len(rows)
    return errors
