"""Gemini Live audio-to-audio voice session used by Cherry's optional real-time mode."""
import asyncio
import io
import json
import queue
import re
import threading
import time


def is_conversation_exit(text):
    words = re.sub(r"[^\w\s]", " ", text.casefold()).split()
    if words and words[0] in {"cherry", "cerry"}:
        words = words[1:]
    return " ".join(words) in {
        "end the conversation", "end conversation", "stop the conversation", "stop conversation",
        "stop talking", "goodbye", "bye", "stop", "stopp", "beenden",
        "gespräch beenden", "unterhaltung beenden", "tschüss", "auf wiedersehen",
    }


class GeminiLiveVoice:
    """Stream microphone PCM to Gemini Live and play native audio replies."""
    MODEL = "gemini-3.8-live"
    INPUT_RATE = 16000
    OUTPUT_RATE = 24000
    FRAMES = 1600                 # 100 ms of mono PCM16

    def __init__(self, api_key, system_instruction, on_event, voice_name="Aoede", share_screen=False, call_audio=False):
        self.api_key = api_key
        self.system_instruction = system_instruction
        self.on_event = on_event
        self.voice_name = voice_name
        self.share_screen = share_screen
        self.call_audio = call_audio
        self._stop = threading.Event()
        self._audio = queue.Queue(maxsize=48)
        self._loop = None
        self._task = None
        self._thread = None
        self._play_thread = None
        self._reply_changed = None
        self._call_directions = []
        self._caller_text = ""
        self._last_question = ""
        self._last_answer = ""
        self._latest_frame = None
        self.recording = None

    def send_direction(self, text):
        """Schedule typed input from Tk on the active call's event loop."""
        text = text.strip()
        if not text or self._reply_changed is None or self._stop.is_set():
            return False
        try:
            self._loop.call_soon_threadsafe(self._add_call_direction, text)
        except RuntimeError:
            return False
        return True

    def _add_call_direction(self, text):
        if self._reply_changed is None or self._stop.is_set():
            return
        self._call_directions.append(text)
        self._emit("direction_sent")
        self._reply_changed.set()

    def _hear_caller(self, text):
        self._caller_text = (self._caller_text + " " + text).strip()[-6000:]
        self._reply_changed.set()

    async def _draft_call_replies(self, models, types):
        changed = self._reply_changed
        while not self._stop.is_set():
            await changed.wait()
            changed.clear()
            # Transcription arrives in fragments, even when Live produces no answer.
            await asyncio.sleep(0.8)
            if changed.is_set() or self._stop.is_set():
                continue
            context = dict(caller=self._caller_text, previous_question=self._last_question,
                           previous_answer=self._last_answer, user_directions=self._call_directions[-16:])
            parts = [types.Part.from_text(text=json.dumps(context, ensure_ascii=False))]
            if self._latest_frame:
                parts.append(types.Part.from_bytes(data=self._latest_frame, mime_type="image/jpeg"))
            self._emit("drafting")
            try:
                response = await asyncio.wait_for(models.generate_content(
                    model="gemini-3.8-flash", contents=parts,
                    config={"system_instruction": self.system_instruction}), timeout=30)
                answer = (response.text or "").strip()
                if not answer:
                    raise ValueError("Gemini returned an empty reply.")
            except Exception as exc:
                if not changed.is_set() and not self._stop.is_set():
                    self._emit("draft_failed", str(exc)[:200] or "Gemini timed out.")
                continue
            if changed.is_set() or self._stop.is_set():
                continue
            self._last_question = self._caller_text or self._last_question
            self._caller_text = ""
            self._last_answer = answer
            self._emit("call_answer", answer)

    def start(self):
        self._thread = threading.Thread(target=self._thread_main, daemon=True,
                                        name="cherry-gemini-live")
        self._thread.start()

    def stop(self):
        if self._stop.is_set():
            return
        self._stop.set()
        if self._loop and self._task:
            try:
                self._loop.call_soon_threadsafe(self._task.cancel)
            except RuntimeError:
                pass

    def _emit(self, kind, value=None):
        try:
            self.on_event(kind, value)
        except Exception:
            pass

    def _thread_main(self):
        try:
            asyncio.run(self._run())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not self._stop.is_set():
                self._emit("error", str(exc)[:300])
        finally:
            self._stop.set()
            self._emit("ended")

    async def _run(self):
        try:
            if not self.call_audio:
                import sounddevice as sd
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise RuntimeError("Real-time voice needs google-genai and sounddevice. Install the updated requirements.") from exc

        client = genai.Client(api_key=self.api_key, http_options={"api_version": "v1beta"})
        config = {
            "response_modalities": ["AUDIO"],
            "system_instruction": "Listen and transcribe the caller." if self.call_audio else self.system_instruction,
            "speech_config": {"voice_config": {"prebuilt_voice_config": {"voice_name": self.voice_name}}},
            "input_audio_transcription": {},
            "output_audio_transcription": {},
            "realtime_input_config": {
                "automatic_activity_detection": {"disabled": False, "silence_duration_ms": 650}
            },
        }
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.current_task()
        if self._stop.is_set():
            return
        if self.share_screen:
            config["context_window_compression"] = {"sliding_window": {}}
        if not self.call_audio:
            self._play_thread = threading.Thread(target=self._play_audio, args=(sd,), daemon=True,
                                                 name="cherry-live-playback")
            self._play_thread.start()
        try:
            async with client.aio.live.connect(model=self.MODEL, config=config) as session:
                self._emit("ready")
                capture = self._capture_call(session, types) if self.call_audio else self._capture(session, sd, types)
                inputs = [asyncio.create_task(capture)]
                if self.call_audio:
                    self._reply_changed = asyncio.Event()
                    inputs.append(asyncio.create_task(self._draft_call_replies(client.aio.models, types)))
                if self.share_screen:
                    inputs.append(asyncio.create_task(self._stream_screen(session, types)))
                try:
                    input_text = ""
                    while not self._stop.is_set():
                        # The SDK receive iterator ends after a completed turn; reopen it
                        # on the same session so the next spoken turn is received too.
                        async for response in session.receive():
                            if self._stop.is_set():
                                break
                            content = getattr(response, "server_content", None)
                            if content is None:
                                continue
                            incoming = getattr(content, "input_transcription", None)
                            if incoming and getattr(incoming, "text", None):
                                text = incoming.text.strip()
                                input_text = (input_text + " " + text).strip()
                                if not self.call_audio and is_conversation_exit(input_text):
                                    self._emit("end_requested")
                                    return
                                self._emit("caller_text" if self.call_audio else "user_text", text)
                                if self.call_audio and text:
                                    self._hear_caller(text)
                            if self.call_audio:
                                if getattr(content, "turn_complete", False):
                                    input_text = ""
                                continue
                            outgoing = getattr(content, "output_transcription", None)
                            if outgoing and getattr(outgoing, "text", None):
                                self._emit("assistant_text", outgoing.text)
                            turn = getattr(content, "model_turn", None)
                            if turn and not self.call_audio:
                                for part in turn.parts or []:
                                    inline = getattr(part, "inline_data", None)
                                    data = getattr(inline, "data", None) if inline else None
                                    if data:
                                        try:
                                            self._audio.put_nowait(data)
                                        except queue.Full:
                                            self._emit("warning", "Audio playback fell behind; dropping an old audio chunk.")
                            if getattr(content, "interrupted", False):
                                self._clear_audio()
                                self._emit("interrupted")
                            if getattr(content, "turn_complete", False):
                                self._emit("turn_complete")
                                input_text = ""
                finally:
                    self._reply_changed = None
                    for task in inputs:
                        task.cancel()
                    await asyncio.gather(*inputs, return_exceptions=True)
        finally:
            self._stop.set()
            self._clear_audio()
            if self._play_thread:
                await asyncio.to_thread(self._play_thread.join)
            if self.call_audio:
                await client.aio.aclose()

    @staticmethod
    def _screen_jpeg():
        from PIL import ImageGrab
        frame = ImageGrab.grab(all_screens=False)
        frame.thumbnail((1600, 1200))
        with io.BytesIO() as output:
            if frame.mode != "RGB":
                frame = frame.convert("RGB")
            frame.save(output, format="JPEG", quality=72)
            return output.getvalue()

    async def _stream_screen(self, session, types):
        previous = None
        last_sent = 0.0
        try:
            while not self._stop.is_set():
                frame = await asyncio.to_thread(self._screen_jpeg)
                if self._stop.is_set():
                    return
                if self.call_audio:
                    self._latest_frame = frame
                elif frame != previous or time.monotonic() - last_sent >= 10:
                    await session.send_realtime_input(video=types.Blob(data=frame, mime_type="image/jpeg"))
                    previous = frame
                    last_sent = time.monotonic()
                await asyncio.sleep(1)
        except Exception as exc:
            self._emit("error", f"Screen sharing failed: {str(exc)[:240]}")
            self.stop()

    async def _capture(self, session, sd, types):
        try:
            with sd.InputStream(samplerate=self.INPUT_RATE, channels=1, dtype="int16",
                                blocksize=self.FRAMES) as stream:
                while not self._stop.is_set():
                    if stream.read_available < self.FRAMES:
                        await asyncio.sleep(0.02)
                        continue
                    data, _overflow = stream.read(self.FRAMES)
                    if self._stop.is_set():
                        return
                    await session.send_realtime_input(audio=types.Blob(
                        data=data.tobytes(), mime_type=f"audio/pcm;rate={self.INPUT_RATE}"))
        except asyncio.CancelledError:
            raise

        except Exception as exc:
            self._emit("error", f"Microphone failed: {str(exc)[:240]}")
            self.stop()

    async def _capture_call(self, session, types):
        """Capture the default Windows playback endpoint, including headphones."""
        try:
            from call_recording import CallRecording, playback_input
            with playback_input() as (device_name, rate, read):
                try:
                    self.recording = CallRecording(rate)
                    self._emit("call_ready", device_name)
                    while not self._stop.is_set():
                        pcm = read()
                        if pcm is None:
                            await asyncio.sleep(0.02)
                            continue
                        if self._stop.is_set():
                            return
                        self.recording.write_audio(pcm)
                        await session.send_realtime_input(audio=types.Blob(
                            data=pcm, mime_type=f"audio/pcm;rate={rate}"))
                finally:
                    if self.recording:
                        self.recording.finish()
        except ImportError as exc:
            self._emit("error", f"Windows call audio needs the updated requirements: {exc}")
            self.stop()
        except Exception as exc:
            self._emit("error", f"Call audio failed: {str(exc)[:240]}")
            self.stop()

    def _play_audio(self, sd):
        import numpy as np
        try:
            with sd.OutputStream(samplerate=self.OUTPUT_RATE, channels=1, dtype="int16") as stream:
                while not self._stop.is_set():
                    try:
                        chunk = self._audio.get(timeout=0.15)
                    except queue.Empty:
                        continue
                    if chunk:
                        stream.write(np.frombuffer(chunk, dtype=np.int16))
        except Exception as exc:
            if not self._stop.is_set():
                self._emit("error", f"Audio playback failed: {str(exc)[:240]}")
                self._stop.set()
                if self._loop and self._task:
                    self._loop.call_soon_threadsafe(self._task.cancel)

    def _clear_audio(self):
        while True:
            try:
                self._audio.get_nowait()
            except queue.Empty:
                return
