"""Temporary Windows desktop and playback recording for Call assist."""
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import tempfile
import time
import wave


@contextmanager
def playback_input():
    """Open Windows desktop audio and provide nonblocking reads of mono PCM."""
    import numpy as np
    import pyaudiowpatch as pa
    with pa.PyAudio() as audio:
        device = audio.get_default_wasapi_loopback()
        rate = int(device["defaultSampleRate"])
        channels = device["maxInputChannels"]
        frames = rate // 10
        stream = audio.open(format=pa.paInt16, channels=channels, rate=rate, input=True,
                            input_device_index=device["index"], frames_per_buffer=frames)
        def read():
            if not stream.is_active():
                raise RuntimeError("Playback device disconnected.")
            available = stream.get_read_available()
            if available == 0:
                return None
            raw = stream.read(min(frames, available), exception_on_overflow=False)
            return np.frombuffer(raw, dtype="<i2").reshape(-1, channels).mean(axis=1).astype("<i2").tobytes()
        try:
            yield device["name"], rate, read
        finally:
            stream.close()


def record_desktop_mp3(path, stop):
    capture_error = None
    with playback_input() as (_, rate, read):
        recording = CallRecording(rate, video=False)
        try:
            while not stop.is_set():
                pcm = read()
                if pcm:
                    recording.write_audio(pcm)
                else:
                    stop.wait(0.02)
        except Exception as exc:
            capture_error = exc
        finally:
            recording.finish()
    try:
        recording.export(path, video=False)
    except Exception as exc:
        recovery = Path(tempfile.mkdtemp(prefix="cherry-recovered-")) / "desktop.wav"
        os.replace(recording.audio, recovery)
        raise RuntimeError(f"Could not save MP3: {exc}. Recorded audio is available at {recovery}") from exc
    finally:
        recording.discard()
    if capture_error:
        raise RuntimeError(f"Capture stopped early: {capture_error}. Partial recording saved to {path}")


class CallRecording:
    def __init__(self, rate, video=True):
        import imageio_ffmpeg
        self.ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        self.temp = tempfile.TemporaryDirectory(prefix="cherry-call-")
        root = Path(self.temp.name)
        self.video = root / "desktop.mkv"
        self.audio = root / "call.wav"
        self.rate = rate
        self.samples = 0
        self.started = time.monotonic()
        self.wav = None
        self.process = None
        try:
            self.wav = wave.open(str(self.audio), "wb")
            self.wav.setparams((1, 2, rate, 0, "NONE", ""))
            if not video:
                return
            self.process = subprocess.Popen([
                self.ffmpeg, "-loglevel", "error", "-f", "gdigrab", "-framerate", "10",
                "-i", "desktop", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                str(self.video)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            if self.wav:
                self.wav.close()
            self.temp.cleanup()
            raise

    def _silence_until(self, target):
        remaining = target - self.samples
        while remaining > 0:
            count = min(self.rate, remaining)
            self.wav.writeframesraw(bytes(2 * count))
            self.samples += count
            remaining -= count

    def write_audio(self, pcm):
        count = len(pcm) // 2
        start = round((time.monotonic() - self.started) * self.rate) - count
        if start - self.samples > self.rate // 5:
            self._silence_until(start)
        self.wav.writeframesraw(pcm)
        self.samples += count

    def finish(self):
        try:
            self._silence_until(round((time.monotonic() - self.started) * self.rate))
        finally:
            try:
                self.wav.close()
            finally:
                if self.process:
                    try:
                        self.process.communicate(b"q\n", timeout=8)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.communicate()

    def export(self, destination, video):
        target = Path(destination)
        if video and (self.process.returncode or not self.video.is_file()):
            raise RuntimeError("Desktop capture failed. The call audio can still be saved as MP3.")
        args = (["-i", str(self.video), "-i", str(self.audio), "-map", "0:v", "-map", "1:a",
                 "-c:v", "copy", "-c:a", "aac", "-movflags", "+faststart"] if video else
                ["-i", str(self.audio), "-c:a", "libmp3lame", "-q:a", "3"])
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            output = Path(folder) / ("call.mp4" if video else "call.mp3")
            result = subprocess.run([self.ffmpeg, "-nostdin", "-loglevel", "error", *args, str(output)],
                                    capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:
                raise RuntimeError(result.stderr.decode(errors="replace")[-400:])
            os.replace(output, target)

    def discard(self):
        self.temp.cleanup()
