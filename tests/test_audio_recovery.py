import subprocess
import queue
import tempfile
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import audio_engine
import worknow
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))
import cerry_audio


class AudioRecoveryTests(unittest.TestCase):
    def test_worknow_subtitles_deliver_files_next_to_videos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("lectures/intro.MKV", "lectures/week 1/talk.mov", "unrelated.mp4"):
                video = root / name
                video.parent.mkdir(parents=True, exist_ok=True)
                video.touch()
            task = "Make subtitles for each video in the lectures folder and save them in the same folders."

            def choose(messages):
                self.assertEqual(messages[-1]["content"], task)
                self.assertIn("create_subtitles", messages[0]["content"])
                return '{"tool":"create_subtitles","folder":"project","path":"lectures","recursive":true}'

            cues = {"segs": [{"start": .1, "end": 1.5, "text": "Good morning."}]}
            with patch.object(audio_engine, "analyze", return_value=cues) as transcribe:
                reply = worknow.execute(task, {"project": root}, choose, None, None, lambda _: None,
                                        root / "backups", True, threading.Event(),
                                        audio_model="base", audio_language="en")
            for name in ("lectures/intro.srt", "lectures/week 1/talk.srt"):
                subtitle = root / name
                self.assertIn(str(subtitle.resolve()), reply)
                self.assertIn("00:00:00,100 --> 00:00:01,500\nGood morning.", subtitle.read_text(encoding="utf-8"))
            self.assertFalse((root / "unrelated.srt").exists())
            self.assertEqual(transcribe.call_count, 2)
            self.assertEqual(transcribe.call_args.kwargs["model_name"], "base")
            self.assertEqual(transcribe.call_args.kwargs["language"], "en")

    def test_batch_subtitles_skip_existing_and_protected_and_keep_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("lectures/a.mp4", "lectures/a.mov", "lectures/a.mp4.mkv",
                         "lectures/nested/b.MP4", "lectures/broken.mp4", "lectures/.git/private.mov"):
                video = root / name
                video.parent.mkdir(parents=True, exist_ok=True)
                video.touch()
            existing = root / "lectures/a.mov.srt"
            existing.write_text("custom subtitles", encoding="utf-8")

            def transcribe(src, **kwargs):
                if src.name == "broken.mp4":
                    raise RuntimeError("decoder failed")
                return {"segs": [{"start": .289, "end": 60.2, "text": "Héllo"}]}

            with patch.object(audio_engine, "analyze", side_effect=transcribe) as analyze:
                report = audio_engine.create_subtitles(root, "lectures")
                self.assertEqual(analyze.call_count, 4)
                self.assertIn("Saved 3 subtitle file(s), skipped 1, failed 1", report)
                self.assertIn("decoder failed", report)
                self.assertEqual(existing.read_text(encoding="utf-8"), "custom subtitles")
                for name in ("a.mp4.srt", "a.mp4.mkv.srt", "nested/b.srt"):
                    content = (root / "lectures" / name).read_text(encoding="utf-8")
                    self.assertIn("00:00:00,289 --> 00:01:00,200\nHéllo", content)
                audio_engine.create_subtitles(root, "lectures/a.mp4")
                self.assertEqual(analyze.call_count, 4)
                with self.assertRaises(ValueError):
                    audio_engine.create_subtitles(root, "../other")

    def test_batch_subtitles_preserve_completed_work_on_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("a.mp4", "b.mp4", "c.mp4"):
                (root / name).touch()
            result = {"segs": [{"start": 0, "end": 1, "text": "Ready."}]}
            with patch.object(audio_engine, "analyze", side_effect=[result, audio_engine.Stopped()]) as analyze:
                report = audio_engine.create_subtitles(root, ".")
            self.assertEqual(analyze.call_count, 2)
            self.assertIn("Stopped. Saved 1", report)
            self.assertEqual(list(root.glob("*.srt")), [root / "a.srt"])

    def test_new_sidecar_created_during_transcription_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "video.mp4").touch()
            dest = root / "video.srt"

            def transcribe(*args, **kwargs):
                dest.write_text("manually saved", encoding="utf-8")
                return {"segs": [{"start": 0, "end": 1, "text": "transcribed"}]}

            with patch.object(audio_engine, "analyze", side_effect=transcribe):
                report = audio_engine.create_subtitles(root, "video.mp4")
            self.assertIn("skipped 1", report)
            self.assertEqual(dest.read_text(encoding="utf-8"), "manually saved")
            self.assertFalse(list(root.glob(".cherry-subtitles-*")))

    def test_end_keeps_recognized_phrases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "clip.wav"
            clip.touch()
            job = cerry_audio.Job(1, clip, "small", "en", False, "auto",
                                  SimpleNamespace(dir=root, docs=root / "documents"))
            jobs = cerry_audio.AudioQueue(queue.Queue())

            def interrupted(*args, **kwargs):
                args[8]({"start": 1, "text": "first phrase"})
                job.keep_transcript = True
                jobs.stop(job)
                raise audio_engine.Stopped()

            with patch.object(audio_engine, "analyze", side_effect=interrupted):
                jobs._run(job)
            self.assertEqual(job.status, "Done")
            self.assertIn("Partial audio transcript", job.out.read_text(encoding="utf-8"))
            self.assertIn("first phrase", job.text)

    def test_full_transcript_available_before_speakers_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "clip.wav"
            clip.touch()
            job = cerry_audio.Job(1, clip, "small", "en", True, "auto",
                                  SimpleNamespace(dir=root, docs=root / "documents"))
            jobs = cerry_audio.AudioQueue(queue.Queue(), lambda: "test")

            def stage(request, callbacks, stop):
                if request["stage"] == "Transcription":
                    return dict(segs=[{"start": 0, "text": "finished speech"}], duration=1,
                                model="small", language="en", probability=1)
                self.assertIn("finished speech", job.out.read_text(encoding="utf-8"))
                job.keep_transcript = True
                raise audio_engine.Stopped()

            with patch.object(audio_engine, "_run_stage", side_effect=stage):
                jobs._run(job)
            self.assertEqual(job.status, "Done")
            self.assertEqual(len(list(job.ws.docs.iterdir())), 1)

    def test_worker_exits_then_speaker_failure_preserves_retry_transcript(self):
        # Exercise real pipe shutdown and abnormal exits without loading a speech model.
        program = """
import json, os, sys
r = json.load(sys.stdin)
if r['stage'] != 'Transcription' or not r['conservative']:
    os._exit(19)
assert not r['words']
print(json.dumps(['result', {'segs': [{'start': 0, 'text': 'hello'}]}]))
"""
        popen = subprocess.Popen
        with patch.object(audio_engine.subprocess, "Popen",
                          side_effect=lambda args, **opts: popen([sys.executable, "-c", program], **opts)):
            result = audio_engine.analyze("example.wav", label_speakers=True, token="test")
        self.assertEqual(result["lines"], ["[00:00:00] hello"])
        self.assertIn("Speaker labels skipped", result["warning"])

    def test_cancel_interrupts_worker_during_native_call(self):
        popen = subprocess.Popen
        with patch.object(audio_engine.subprocess, "Popen", side_effect=lambda args, **opts:
                          popen([sys.executable, "-c", "import time; time.sleep(60)"], **opts)):
            with self.assertRaises(audio_engine.Stopped):
                audio_engine.analyze("example.wav", should_stop=lambda: True)
