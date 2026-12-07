"""Audio file operations shared by the pipeline stages."""
import hashlib
import json
import re
import subprocess
import wave
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse
from functools import lru_cache

def _write_json(path, data):
    """Atomic local checkpoint; Google credentials are never serialized here."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)

def _safe_title(title):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", str(title))
    return re.sub(r"\s+", " ", value).strip(" .")[:100] or "Untitled video"

def _run(args):
    """Run an argument list (never a shell string), surfacing useful stderr."""
    process = subprocess.run([str(arg) for arg in args], capture_output=True, text=True)
    if process.returncode:
        raise RuntimeError(f"{args[0]} failed:\n{process.stderr[-4000:]}")
    return process.stdout

def _duration(path):
    """All working WAVs use PCM; wave avoids extra decoding just for duration."""
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() / audio.getframerate()

def _digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()

def _normalize_link(link, expected=None):
    if not isinstance(link, str) or not link.strip():
        raise ValueError('Provide a nonempty YouTube HTTP(S) link.')
    parsed = urlparse(link.strip())
    host = (parsed.hostname or '').lower()
    if (parsed.scheme not in {'http', 'https'} or parsed.username or parsed.password
            or host not in {'youtube.com', 'www.youtube.com', 'm.youtube.com',
                            'music.youtube.com', 'youtu.be', 'www.youtu.be'}):
        raise ValueError('Provide a YouTube HTTP(S) video or playlist link.')
    query = parse_qs(parsed.query)
    video_id = ''
    if host in {'youtu.be', 'www.youtu.be'}:
        video_id = parsed.path.strip('/').split('/')[0]
    elif parsed.path.rstrip('/') == '/watch':
        video_id = query.get('v', [''])[0]
    else:
        parts = parsed.path.strip('/').split('/')
        if len(parts) == 2 and parts[0] in {'shorts', 'live', 'embed'}:
            video_id = parts[1]
    # Explicit playlist methods may extract list= from a watch link.
    if expected != 'playlist' and video_id:
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
            raise ValueError('A YouTube video ID must contain 11 letters, digits, underscores or hyphens.')
        return 'https://www.youtube.com/watch?' + urlencode({'v': video_id}), 'video'
    playlist_id = query.get('list', [''])[0]
    if playlist_id and (expected == 'playlist' or parsed.path.rstrip('/') == '/playlist'):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', playlist_id):
            raise ValueError('Invalid playlist ID.')
        if expected == 'video':
            raise ValueError('Use a single-video link for this method.')
        return 'https://www.youtube.com/playlist?' + urlencode({'list': playlist_id}), 'playlist'
    raise ValueError('Provide a video link or a playlist link with a list= ID.')

def _slice(path, start, end, destination):
    """Slice by sample index so WAV duration and stored timestamps agree."""
    with wave.open(str(path), "rb") as source:
        rate = source.getframerate()
        first = max(0, round(start * rate))
        last = min(source.getnframes(), round(end * rate))
        if last <= first:
            raise ValueError("Audio interval is shorter than one sample.")
        source.setpos(first)
        frames = source.readframes(last - first)
        temporary = destination.with_name(destination.stem + ".partial.wav")
        with wave.open(str(temporary), "wb") as output:
            output.setnchannels(source.getnchannels())
            output.setsampwidth(source.getsampwidth())
            output.setframerate(rate)
            output.writeframes(frames)
        temporary.replace(destination)
    return first / rate, last / rate

