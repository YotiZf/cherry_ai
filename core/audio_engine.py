"""Cerry audio engine - no GUI.  Decode, transcribe (faster-whisper) and label speakers (pyannote).

Used by cerry_audio.py (the window with the job list).  Everything that takes time reports its progress through
callbacks and can be stopped between steps:
    on_status(text)                       what is happening now ("Decoding audio ...", "Loading model ...")
    on_progress(done_seconds, total)      how far the transcription has come, in seconds of audio
    on_segment({start, end, text})        every transcribed sentence, as soon as it exists (live preview)
    on_step(name, completed, total)       progress of the speaker step
    should_stop() -> bool                 asked after every sentence; True raises Stopped
Needs: pip install faster-whisper        (speaker labels also: pip install pyannote.audio, plus HF_TOKEN in key.env)
"""
import bisect
import atexit
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

VIDEO_EXT = {'.mp4', '.m4v', '.mkv', '.webm', '.mov', '.avi', '.wmv', '.mpeg', '.mpg', '.3gp'}
AUDIO_EXT = VIDEO_EXT | {'.mp3', '.wav', '.m4a', '.flac', '.ogg', '.oga', '.opus', '.aac', '.wma',
                         '.amr', '.aiff', '.aif', '.ac3'}
MODEL_CHOICES = ['tiny', 'base', 'small', 'medium', 'large-v3-turbo']
DIARIZATION_MODEL = 'pyannote/speaker-diarization-community-1'
DEVICE, COMPUTE = 'cpu', 'int8'          # use 'cuda' / 'float16' if you have an NVIDIA GPU
ATTACH_LIMIT = 20000                      # characters of transcript attached directly to the next message
MAX_GAP = 2.0                             # seconds of silence that start a new transcript line
_MODELS = {}
_PIPE = {}


class Stopped(Exception):
    """Raised when the user pressed Stop."""


def fmt_time(sec):
    sec = int(max(0, sec))
    return f'{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}'


def fmt_short(sec):
    """'45 s', '7 min 20 s', '1 h 05 min' - for 'about ... left'."""
    sec = int(max(0, sec))
    if sec < 60:
        return f'{sec} s'
    if sec < 3600:
        return f'{sec // 60} min {sec % 60:02d} s'
    return f'{sec // 3600} h {sec % 3600 // 60:02d} min'


def estimate(done, total, elapsed):
    """-> (fraction 0..1, speed in audio-seconds per second, seconds left or None)."""
    frac = min(max(done / total, 0.0), 1.0) if total else 0.0
    if elapsed <= 0 or done <= 0:
        return frac, 0.0, None
    speed = done / elapsed
    return frac, speed, max(total - done, 0.0) / speed


def get_model(name):
    if name not in _MODELS:
        from faster_whisper import WhisperModel
        _MODELS.clear()                   # keep only one model in RAM
        _MODELS[name] = WhisperModel(name, device=DEVICE, compute_type=COMPUTE)
    return _MODELS[name]


def model_is_loaded(name):
    return name in _MODELS


def _decode_with_av(path):
    """Fallback decoder that also works with old PyAV versions."""
    import av
    import numpy as np
    container = av.open(str(path))
    chunks = []

    def take(frames):
        if frames is None:
            return
        if not isinstance(frames, (list, tuple)):
            frames = [frames]
        for fr in frames:
            if fr is not None:
                chunks.append(fr.to_ndarray().reshape(-1))

    try:
        stream = next(s for s in container.streams if s.type == 'audio')
        resampler = av.AudioResampler(format='s16', layout='mono', rate=16000)
        for frame in container.decode(stream):
            take(resampler.resample(frame))
        try:
            take(resampler.resample(None))
        except Exception:
            pass
    finally:
        container.close()
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    pcm = np.empty(sum(chunk.size for chunk in chunks), dtype=np.float32)
    offset = 0
    for chunk in chunks:
        pcm[offset:offset + chunk.size] = chunk
        offset += chunk.size
    pcm /= 32768.0
    return pcm


def decode(path):
    """Any audio/video file -> 16 kHz mono float32 array."""
    try:
        from faster_whisper import decode_audio
        return decode_audio(str(path), sampling_rate=16000)
    except TypeError as e:               # old PyAV: av.open() has no 'metadata_errors'
        if 'metadata_errors' not in str(e):
            raise
    return _decode_with_av(path)


def transcribe_file(path, model_name='small', language=None, on_progress=None, words=False,
                    on_segment=None, on_status=None, should_stop=None, conservative=False, hint=None, keep_audio=True):
    """Decode once, transcribe, and keep the audio array for the speaker step."""
    say = on_status or (lambda t: None)
    stop = should_stop or (lambda: False)
    say('Loading the transcription model (the first time this downloads it) ...')
    model = get_model(model_name)
    if stop():
        raise Stopped()
    say('Extracting audio from video ...' if Path(path).suffix.lower() in VIDEO_EXT else 'Decoding audio ...')
    audio = decode(path)
    if stop():
        raise Stopped()
    say('Transcribing ...')
    segments, info = model.transcribe(audio, language=language, beam_size=1, initial_prompt=hint or None, vad_filter=not conservative,
                                      word_timestamps=words)
    duration = float(getattr(info, 'duration', 0) or 0) or len(audio) / 16000.0
    if not keep_audio:
        audio = None
    if on_progress:
        on_progress(0.0, duration)
    segs = []
    for seg in segments:
        if stop():
            raise Stopped()
        text = seg.text.strip()
        if text:
            w = [(x.start, x.end, x.word) for x in (getattr(seg, 'words', None) or [])]
            segs.append({'start': seg.start, 'end': seg.end, 'text': text, 'words': w})
            if on_segment:
                on_segment({'start': seg.start, 'end': seg.end, 'text': text, 'words': w})
        if on_progress:
            on_progress(min(seg.end, duration), duration)
    if on_progress:
        on_progress(duration, duration)
    return {'segs': segs, 'audio': audio, 'language': getattr(info, 'language', '?'),
            'probability': float(getattr(info, 'language_probability', 0) or 0),
            'duration': duration, 'model': model_name, 'speakers': 0}


def get_pipeline(token):
    if 'p' not in _PIPE:
        from pyannote.audio import Pipeline
        pipe = Pipeline.from_pretrained(DIARIZATION_MODEL, token=token)
        if DEVICE == 'cuda':
            import torch
            pipe.to(torch.device('cuda'))
        _PIPE['p'] = pipe
    return _PIPE['p']


def diarize(audio, num_speakers=None, token=None, on_step=None, should_stop=None):
    """Return a sorted list of (start, end, label) speech turns, one speaker at a time."""
    if not token:
        raise RuntimeError('HF_TOKEN is missing in key.env (needed once to download the speaker model).')
    import torch
    pipe = get_pipeline(token)
    wave = torch.from_numpy(audio).unsqueeze(0)
    kwargs = {'num_speakers': int(num_speakers)} if num_speakers else {}

    def hook(step_name, step_artifact=None, file=None, total=None, completed=None):
        if should_stop and should_stop():
            raise Stopped()
        if on_step:
            on_step(step_name, completed, total)

    data = {'waveform': wave, 'sample_rate': 16000}
    try:
        out = pipe(data, hook=hook, **kwargs)
    except TypeError:                    # an older pyannote without the hook argument
        out = pipe(data, **kwargs)
    ann = getattr(out, 'exclusive_speaker_diarization', None)
    if ann is None:
        ann = getattr(out, 'speaker_diarization', None)
    if ann is None:
        ann = out
    try:
        turns = [(t.start, t.end, s) for t, s in ann]
    except (TypeError, ValueError):
        turns = [(t.start, t.end, s) for t, _, s in ann.itertracks(yield_label=True)]
    return sorted(turns)


def speaker_at(t, turns, starts):
    """Speaker whose turn contains t; otherwise the nearest turn within 1 s; otherwise None."""
    i = bisect.bisect_right(starts, t) - 1
    if i >= 0 and turns[i][0] <= t <= turns[i][1]:
        return turns[i][2]
    best, dist = None, 1.0
    for j in (i, i + 1):
        if 0 <= j < len(turns):
            d = min(abs(t - turns[j][0]), abs(t - turns[j][1]))
            if d <= dist:
                best, dist = turns[j][2], d
    return best


def make_lines(res, turns=None):
    """Return (lines, number_of_speakers). Without turns: one line per segment, no speaker names."""
    if not turns:
        return [f"[{fmt_time(s['start'])}] {s['text']}" for s in res['segs']], 0
    starts = [t[0] for t in turns]
    names, units = {}, []
    for seg in res['segs']:
        parts = seg['words'] or [(seg['start'], seg['end'], ' ' + seg['text'])]
        for ws, we, w in parts:
            units.append((ws, we, w, speaker_at((ws + we) / 2, turns, starts)))
    lines, cur = [], None
    for ws, we, w, spk in units:
        if spk is None:
            spk = cur['spk'] if cur else turns[0][2]
        if cur and spk == cur['spk'] and ws - cur['end'] <= MAX_GAP:
            cur['text'] += w
            cur['end'] = we
        else:
            if cur:
                lines.append(cur)
            cur = {'start': ws, 'end': we, 'spk': spk, 'text': w}
    if cur:
        lines.append(cur)
    out = []
    for ln in lines:
        text = ln['text'].strip()
        if not text:
            continue
        names.setdefault(ln['spk'], f'Speaker {len(names) + 1}')
        out.append(f"[{fmt_time(ln['start'])}] {names[ln['spk']]}: {text}")
    return out, len(names)


class WorkerExited(RuntimeError):
    pass


def _run_stage(request, callbacks, should_stop):
    process = subprocess.Popen([sys.executable, str(Path(__file__).with_name("audio_worker.py"))],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    cleanup = process.kill
    atexit.register(cleanup)
    events = queue.Queue()

    def read_events():
        try:
            for line in process.stdout:
                events.put(json.loads(line))
        except (ValueError, OSError) as exc:
            events.put(("error", str(exc)))
        finally:
            events.put(None)

    reader = threading.Thread(target=read_events, daemon=True)
    reader.start()
    try:
        process.stdin.write(json.dumps(request))
        process.stdin.close()
        result = None
        last_event = time.monotonic()
        while True:
            if should_stop and should_stop():
                raise Stopped()
            try:
                event = events.get(timeout=0.15)
            except queue.Empty:
                if time.monotonic() - last_event > 300:
                    raise TimeoutError(f"{request['stage']} made no progress for five minutes.")
                continue
            last_event = time.monotonic()
            if event is None:
                break
            kind, *args = event
            if kind == "result":
                result = args[0]
            elif kind == "error":
                raise RuntimeError(args[0])
            elif callbacks.get(kind):
                callbacks[kind](*args)
        code = process.wait()
        if code or result is None:
            raise WorkerExited(f"{request['stage']} worker exited (code {code:#x}).")
        return result
    finally:
        process.kill()
        process.wait()
        reader.join()
        process.stdout.close()
        process.stdin.close()
        atexit.unregister(cleanup)


def analyze(path, model_name='small', language=None, label_speakers=False, num_speakers=None,
            token=None, on_progress=None, on_status=None, on_segment=None, on_step=None, should_stop=None,
            on_transcribed=None, hint=None):
    """Transcribe, optionally label speakers. Never fails just because the speaker step fails."""
    callbacks = dict(status=on_status, progress=on_progress, segment=on_segment, step=on_step)
    request = dict(stage="Transcription", path=str(path), model=model_name, language=language,
                   words=True, conservative=False, hint=hint)
    smaller = {"large-v3-turbo": "small", "medium": "small", "small": "base", "base": "tiny"}
    while True:
        if should_stop and should_stop():
            raise Stopped()
        try:
            res = _run_stage(request, callbacks, should_stop)
            break
        except WorkerExited:
            if request["conservative"]:
                raise
            request.update(words=False, conservative=True)
            retry = "without voice detection or word alignment"
        except RuntimeError as exc:
            message = str(exc).casefold()
            if not any(marker in message for marker in ("failed to allocate", "out of memory", "memoryerror", "bad_alloc", "cannot allocate memory")):
                raise
            model = smaller.get(request["model"])
            if model is None:
                raise RuntimeError("Not enough memory to transcribe. Close other models or split the recording.") from exc
            request.update(model=model)
            retry = f"with the smaller {model} model (insufficient memory)"
        if on_status:
            on_status(f"Retrying transcription {retry} ...")
    turns, warning = None, ''
    if label_speakers and res['segs']:
        if on_transcribed:
            on_transcribed(res)
        try:
            if on_status:
                on_status('Identifying speakers (this can take a while on a CPU) ...')
            if not token:
                raise ValueError("HF_TOKEN is missing in key.env.")
            turns = _run_stage(dict(stage="Speaker identification", path=str(path), token=token,
                                    num_speakers=num_speakers), callbacks, should_stop)
        except Stopped:
            raise
        except Exception as e:
            warning = f'Speaker labels skipped: {e}'
    res.pop('audio', None)
    res['lines'], res['speakers'] = make_lines(res, turns)
    if request["model"] != model_name:
        warning = f"Used {request['model']} instead of {model_name} due to limited memory. {warning}".strip()
    res['warning'] = warning
    return res


def subtitle_segments(segments):
    """Use word boundaries and leave silent gaps between subtitle cues."""
    cues = []
    for segment in segments:
        words = segment.get("words") or []
        if not words:
            cues.append(dict(segment))
            continue
        current = None
        for start, end, text in words:
            if not text.strip() or end <= start:
                continue
            if current and (start - current["end"] >= 0.6 or end - current["start"] > 6
                            or len(current["text"]) + len(text) > 84):
                cues.append(current)
                current = None
            if current is None:
                current = dict(start=start, end=end, text=text.lstrip())
            else:
                current["text"] += text
                current["end"] = end
        if current:
            cues.append(current)
    return cues


def build_srt(segments, translate=None, *, avoid_text_in=None):
    """Translate only cue text, keeping the original Whisper timings."""
    def stamp(ms):
        seconds, millis = divmod(ms, 1000)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"

    segments = subtitle_segments(segments)
    cues = []
    for offset in range(0, len(segments), 20):
        batch = segments[offset:offset + 20]
        texts = {str(i): seg["text"] for i, seg in enumerate(batch, offset + 1)}
        if translate:
            answer = translate(json.dumps(texts, ensure_ascii=False)).strip()
            if answer.startswith("```") and answer.endswith("```"):
                answer = "\n".join(answer.splitlines()[1:-1])
            translated = json.loads(answer)
            if not isinstance(translated, dict) or translated.keys() != texts.keys():
                raise ValueError("The translation did not include every subtitle. Try another chat model.")
            texts = translated
        for i, seg in enumerate(batch, offset + 1):
            line = texts[str(i)]
            if not isinstance(line, str) or not line.strip():
                raise ValueError(f"Subtitle {i} has no text.")
            start = max(0, round(seg["start"] * 1000))
            end = max(start + 1, round(seg["end"] * 1000))
            cues.append((start, end, ' '.join(line.split())))
    if avoid_text_in:
        from video_captions import positioned_subtitles
        return positioned_subtitles(avoid_text_in, cues)
    return "\n".join(f"{i}\n{stamp(start)} --> {stamp(end)}\n{text}\n"
                     for i, (start, end, text) in enumerate(cues, 1))


def create_subtitles(root, path, *, recursive=True, model_name='small', language=None,
                     report=None, should_stop=None):
    """Create missing original-language SRT sidecars inside an approved work directory."""
    from local_agent_engine import SKIP_DIRS, protected_name
    from worknow import task_path

    root = Path(root).resolve(strict=True)
    selected = task_path(root, path)
    if model_name not in MODEL_CHOICES:
        raise ValueError(f"Unknown transcription model: {model_name}")
    if not selected.is_dir() and not (selected.is_file() and selected.suffix.lower() in VIDEO_EXT):
        raise ValueError(f"Choose a video or an existing folder: {selected}")
    language = None if language in (None, '', 'auto') else language
    stop = should_stop or (lambda: False)
    say = report or (lambda msg: None)
    saved, skipped, failed = [], [], []

    def scan_error(exc):
        failed.append(str(exc))

    single = selected.is_file()
    start_dir = selected.parent if single else selected
    for folder, dirs, names in os.walk(start_dir, onerror=scan_error):
        if stop():
            break
        directory = Path(folder)
        if directory.resolve() != directory:
            dirs.clear()
            continue
        dirs[:] = sorted(d for d in dirs if recursive and not single and d.lower() not in SKIP_DIRS
                         and not protected_name(d) and (directory / d).resolve() == directory / d)
        videos = sorted(name for name in names if Path(name).suffix.lower() in VIDEO_EXT and not protected_name(name))
        stems = {}
        video_names = {os.path.normcase(name) for name in videos}
        for name in videos:
            stem = os.path.normcase(Path(name).stem)
            stems[stem] = stems.get(stem, 0) + 1
        for name in videos:
            if stop():
                break
            src = directory / name
            if single and src != selected:
                continue
            stem = os.path.normcase(src.stem)
            # A directory can contain clip.mp4, clip.mov and even clip.mp4.mkv.
            basename = name if stems[stem] > 1 or stem in video_names else src.stem
            rel = (directory / (basename + '.srt')).relative_to(root)
            try:
                src = task_path(root, src.relative_to(root))
                dest = task_path(root, rel)
                if os.path.lexists(dest):
                    skipped.append(f"{dest} (already exists)")
                    continue
                before = src.stat()
                say(f"Transcribing {src.relative_to(root)}…")
                result = analyze(src, model_name=model_name, language=language, should_stop=stop,
                                 on_status=lambda msg: say(f"{name}: {msg}"))
                if stop():
                    break
                if not result['segs']:
                    failed.append(f"{src} (no speech detected)")
                    continue
                content = build_srt(result['segs'])
                after = task_path(root, src.relative_to(root)).stat()
                if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                    raise ValueError("Video changed during transcription. Run the task again.")
                dest = task_path(root, rel)
                fd, temp_name = tempfile.mkstemp(dir=dest.parent, prefix=".cherry-subtitles-")
                temp_path = Path(temp_name)
                try:
                    with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
                        stream.write(content)
                    if stop():
                        break
                    task_path(root, rel)
                    # Atomically publish without replacing a sidecar created while transcribing.
                    if os.name == 'nt':
                        os.rename(temp_path, dest)
                    else:
                        os.link(temp_path, dest)
                finally:
                    temp_path.unlink(missing_ok=True)
                saved.append(str(dest))
            except FileExistsError:
                skipped.append(f"{root / rel} (already exists)")
            except Stopped:
                return _subtitle_report(saved, skipped, failed, stopped=True)
            except (OSError, RuntimeError, ValueError) as exc:
                failed.append(f"{src}: {exc}")
    return _subtitle_report(saved, skipped, failed, stopped=stop())


class SubtitleReport(str):
    """Keep sidecar paths separate from user-facing progress text."""


def _subtitle_report(saved, skipped, failed, stopped):
    result = [f"{'Stopped' if stopped else 'Finished'}. Saved {len(saved)} subtitle file(s), "
              f"skipped {len(skipped)}, failed {len(failed)}."]
    if not (saved or skipped or failed or stopped):
        result.append("No supported videos were found.")
    for label, paths in (("Saved", saved), ("Skipped", skipped), ("Failed", failed)):
        if paths:
            result.append(f"**{label}**\n\n" + "\n".join(f"- {p}" for p in paths))
    report = SubtitleReport("\n\n".join(result))
    report.saved = tuple(saved)
    report.failed = tuple(failed)
    return report


def build_text(res, name):
    if res.get("partial"):
        return f"Partial audio transcript of {name}\n" + "\n".join(res["lines"])
    spk = f" | speakers: {res['speakers']}" if res.get('speakers') else ''
    head = (f"Audio transcript of {name} | language: {res['language']} "
            f"({res['probability']:.0%}) | duration: {fmt_time(res['duration'])}{spk} | "
            f"model: {res['model']}")
    return head + '\n' + '\n'.join(res['lines'])


def unique(folder, name):
    p = Path(folder) / name
    n = 2
    while p.exists():
        p = Path(folder) / f'{Path(name).stem}_{n}{Path(name).suffix}'
        n += 1
    return p


def save_transcript(res, src, docs_dir, audio_dir):
    """Copy the audio into the workspace and save the transcript where the workspace search finds it."""
    src = Path(src)
    Path(docs_dir).mkdir(parents=True, exist_ok=True)
    Path(audio_dir).mkdir(parents=True, exist_ok=True)
    if src.parent.resolve() != Path(audio_dir).resolve():
        shutil.copy2(src, unique(audio_dir, src.name))
    text = build_text(res, src.name)
    out = unique(docs_dir, f'{src.stem}_transcript.txt')
    out.write_text(text, encoding='utf-8')
    return out, text
