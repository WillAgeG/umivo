"""Client-side Responses media. A video ID names only an explicit upload in this session."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import io
import math
from pathlib import Path
import re
import wave

AUDIO = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
         ".webm": "audio/webm"}
EXTENSIONS = set(AUDIO) | {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".flac", ".aac", ".opus"}
CALLS = ("video_metadata_call", "video_read_call")
OUTPUTS = tuple(t + "_output" for t in CALLS)
MAX_INLINE = 50 * 1024**2
# Umivo's gateway allows 64 MiB total, including the rest of the conversation.
MAX_HISTORY = 56 * 1024**2


def supported(cfg):
    name = str(cfg.get("model", "")).split("@")[0].split("/")[-1].split(":")[0].lower()
    return name == "gpt-6.3-astra" and cfg.get("provider", "openai-responses") == "openai-responses"


def source(home, key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}\.[a-z0-9]{2,5}", key):
        raise ValueError("Invalid media reference.")
    path = Path(home) / ".state" / "media" / key
    if (path.suffix not in EXTENSIONS or path.resolve() != Path(home).resolve() / ".state" / "media" / key
            or not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("Media unavailable. Attach the file again.")
    return path


@contextmanager
def _open(path):
    import av

    def deny(*args):
        raise ValueError("External resources are disabled.")

    with path.open("rb") as f, av.open(f, io_open=deny, options={
        "format_whitelist": "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,wav,mp3,ogg,flac,aac",
        "protocol_whitelist": "pipe", "enable_drefs": "0",
    }) as container:
        yield container


def _video(c):
    return next((s for s in c.streams.video if not s.disposition & type(s.disposition).attached_pic), None)


def _duration(c, s):
    seconds = float(s.duration * s.time_base) if s.duration else (c.duration or 0) / 1e6
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Unknown duration.")
    return seconds


def _url(mime, data):
    return "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")


def attachment(home, key):
    path = source(home, key)
    try:
        with _open(path) as c:
            video = _video(c)
            if video is not None:
                _duration(c, video)
                return {"type": "input_video_reference", "execution": "client", "video_id": key}
            track = c.streams.audio[0]
            duration = _duration(c, track)
            if duration > 1200:
                raise ValueError("Astra accepts up to 20 minutes per audio clip. Split the recording.")
            # The stream format, rather than a user-supplied extension, determines the data URL.
            mime = {"wav": "audio/wav", "mp3": "audio/mpeg", "mov": "audio/mp4",
                    "ogg": "audio/ogg", "matroska": "audio/webm"}.get(c.format.name.split(",")[0])
            if mime and path.stat().st_size * 4 // 3 < MAX_INLINE - 64:
                url = _url(mime, path.read_bytes())
            else:
                sound = _audio(c, track, 0, duration)
                if not sound:
                    raise ValueError("Empty audio.")
                url = sound["audio_url"]
            return {"type": "input_audio", "audio_url": url}
    except ImportError:
        raise ValueError("Media support requires PyAV. Install the av package.") from None
    except Exception as exc:
        if type(exc) is ValueError and str(exc).startswith("Astra "):
            raise
        raise ValueError("Cannot decode recording. Check its format and duration.") from None


def video_ids(items):
    return {p["video_id"] for it in items if isinstance(it, dict) and it.get("role") == "user"
            and isinstance(it.get("content"), list)
            for p in it["content"] if isinstance(p, dict) and p.get("type") == "input_video_reference"
            and p.get("execution") == "client" and isinstance(p.get("video_id"), str)}


def inline_size(value):
    if isinstance(value, dict):
        return sum(inline_size(v) for v in value.values())
    if isinstance(value, list):
        return sum(map(inline_size, value))
    return len(value) if isinstance(value, str) and value.startswith("data:") else 0


def _seek(c, stream, start):
    if start:
        c.seek(int(start / stream.time_base) + (stream.start_time or 0), stream=stream)


def _audio(c, s, start, end, check=None):
    import av
    rate = 16000
    left, right = round(start * rate), round(end * rate)
    if right - left < rate // 80 or (right - left) * 2 * 4 // 3 > MAX_INLINE - 128:
        raise ValueError("Astra needs a shorter recording or an interval of at least 12.5 ms.")
    _seek(c, s, start)
    resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
    pcm = bytearray()
    origin = float((s.start_time or 0) * s.time_base)
    target_bytes = (right - left) * 2
    next_pos = left

    def take(chunk) -> None:
        nonlocal next_pos
        pos = round((float(chunk.time) - origin) * rate) if chunk.time is not None else next_pos
        rem = (target_bytes - len(pcm)) // 2
        lo, hi = max(0, left - pos), min(chunk.samples, right - pos)
        if hi > lo and rem > 0:
            hi = min(hi, lo + rem)
            pcm.extend(bytes(chunk.planes[0])[2 * lo:2 * hi])
        next_pos = pos + chunk.samples

    for frame in c.decode(s):
        if check:
            check()
        for chunk in resampler.resample(frame):
            take(chunk)
        if len(pcm) >= target_bytes or (frame.time or 0) - origin >= end:
            break
    if len(pcm) < target_bytes:
        for chunk in resampler.resample(None):
            take(chunk)
    if len(pcm) < rate // 40:
        return None
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "NONE"))
        w.writeframes(pcm)
    return {"start_seconds": start, "audio_url": _url("audio/wav", buf.getvalue())}


def _frames(c, s, start, end, opts, budget, check):
    fps = float(opts["fps"])
    if not 0 < fps <= 120 or (end - start) * fps > 512:
        raise ValueError("Request a shorter interval or a lower frame rate.")
    size, crop = opts.get("size"), opts.get("crop")
    if size:
        w, h = int(size["width"]), int(size["height"])
        if min(w, h) <= 0 or w * h > 16777216:
            raise ValueError("Invalid frame size.")
    _seek(c, s, start)
    origin = float((s.start_time or 0) * s.time_base)
    out = []
    target = start
    for frame in c.decode(s):
        if check:
            check()
        ts = float(frame.time) - origin
        if ts >= end or target >= end:
            break
        if ts + 1e-6 < target or (out and ts <= out[-1]["timestamp_seconds"]):
            continue
        if frame.width * frame.height > 67108864:
            raise ValueError("Frame too large.")
        image = frame.to_image()
        if frame.rotation:
            image = image.rotate(frame.rotation, expand=True)
        if crop:
            x, y = int(crop["x"]), int(crop["y"])
            r, b = x + int(crop["width"]), y + int(crop["height"])
            if not (0 <= x < r <= image.width and 0 <= y < b <= image.height):
                raise ValueError("Invalid crop.")
            image = image.crop((x, y, r, b))
        if size:
            image = image.resize((w, h))
        buf = io.BytesIO()
        image.save(buf, "JPEG", quality=90)
        url = _url("image/jpeg", buf.getvalue())
        budget -= len(url)
        if budget < 0:
            raise ValueError("Request a shorter interval.")
        out.append({"timestamp_seconds": ts, "image_url": url})
        target = start + (math.floor((ts - start + 1e-6) * fps) + 1) / fps
    return out


def result(home, items, call, check=None):
    kind = call["type"]
    key = call.get("video_id")
    try:
        if key not in video_ids(items) or call.get("execution") != "client":
            raise ValueError("Unknown video.")
        path = source(home, key)
        with _open(path) as c:
            s = _video(c)
            duration = _duration(c, s)
            if kind == "video_metadata_call":
                first = next(c.decode(s))
                w, h = first.width, first.height
                if first.rotation % 180:
                    w, h = h, w
                data = dict(duration_seconds=duration, width=w, height=h,
                            source_fps=float(s.average_rate or s.guessed_rate), has_audio=bool(c.streams.audio))
            else:
                start, end = float(call["start_seconds"]), min(float(call["end_seconds"]), duration)
                if not 0 <= start < end:
                    raise ValueError("Invalid interval.")
                data = {}
                budget = MAX_HISTORY - inline_size(items)
                if "frames" in call["modalities"]:
                    frames = _frames(c, s, start, end, call["frames"], budget, check)
                    if frames:
                        data["frames"] = frames
                if "audio" in call["modalities"] and c.streams.audio:
                    with _open(path) as audio:
                        sound = _audio(audio, audio.streams.audio[0], start, end, check)
                    if sound:
                        data["audio"] = sound
                if inline_size(data) > budget:
                    raise ValueError("Oversized result.")
                if not data:
                    data = "No requested frames or audio in this interval."
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, ArithmeticError, StopIteration, ImportError):
        data = "Video read unavailable. Check the video ID or request a shorter interval at lower resolution."
    return dict(type=kind + "_output", execution="client", status="completed", call_id=call["call_id"], output=data)


def without_recordings(items):
    """Keep the text on model switches. Never forward a video call or its payload without the tool."""
    clean = []
    for item in items:
        if not isinstance(item, dict):
            clean.append(item)
            continue
        if item.get("type") in CALLS + OUTPUTS:
            continue
        parts = item.get("content")
        if isinstance(parts, list) and item.get("role") == "user" and any(
                isinstance(p, dict) and p.get("type") in ("input_audio", "input_video_reference") for p in parts):
            item = {**item, "content": [
                {"type": "input_text", "text": "[recording omitted for this model]"}
                if isinstance(p, dict) and p.get("type") in ("input_audio", "input_video_reference") else p
                for p in parts]}
        clean.append(item)
    return clean
