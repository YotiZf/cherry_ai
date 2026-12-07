import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from PIL import Image
from realtime_voice import GeminiLiveVoice


def test_direction_and_caller_transcript_produce_panel_answer_without_live_output():
    events = []
    live = GeminiLiveVoice("test", "draft", lambda *event: events.append(event), call_audio=True)
    models = SimpleNamespace(generate_content=AsyncMock(return_value=SimpleNamespace(text="I can start Monday.")))
    types = SimpleNamespace(Part=SimpleNamespace(from_text=lambda text: text))
    assert not live.send_direction("before connecting")

    async def run():
        live._loop = asyncio.get_running_loop()
        live._reply_changed = asyncio.Event()
        assert not live.send_direction(" ")
        assert live.send_direction(" Answer professionally ")
        await asyncio.sleep(0)
        live._hear_caller("When can")
        live._hear_caller("you start?")
        task = asyncio.create_task(live._draft_call_replies(models, types))
        async def wait_for_answer():
            while not any(kind == "call_answer" for kind, _ in events):
                await asyncio.sleep(0.01)
        try:
            await asyncio.wait_for(wait_for_answer(), timeout=5)
        finally:
            live.stop()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    context = json.loads(models.generate_content.await_args.kwargs["contents"][0])
    assert context["caller"] == "When can you start?"
    assert context["user_directions"] == ["Answer professionally"]
    assert ("call_answer", "I can start Monday.") in events
    assert not live.send_direction("after stopping")


def test_primary_screen_is_encoded_in_memory():
    import io
    source = Image.new("RGB", (2000, 1000))
    with patch("PIL.ImageGrab.grab", return_value=source) as grab:
        frame = GeminiLiveVoice._screen_jpeg()
    grab.assert_called_once_with(all_screens=False)
    with Image.open(io.BytesIO(frame)) as image:
        assert image.format == "JPEG"
        assert image.size == (1600, 800)


def test_sends_one_video_frame_and_stops():
    live = GeminiLiveVoice("test", "", Mock(), share_screen=True)
    session = SimpleNamespace(send_realtime_input=AsyncMock(side_effect=lambda **_: live.stop()))
    with patch.object(live, "_screen_jpeg", return_value=b"frame"), patch("realtime_voice.asyncio.sleep", new_callable=AsyncMock):
        asyncio.run(live._stream_screen(session, SimpleNamespace(Blob=dict)))
    session.send_realtime_input.assert_awaited_once_with(video={"data": b"frame", "mime_type": "image/jpeg"})


def test_stop_during_capture_discards_frame():
    live = GeminiLiveVoice("test", "", Mock(), share_screen=True)
    session = SimpleNamespace(send_realtime_input=AsyncMock())
    with patch.object(live, "_screen_jpeg", side_effect=live.stop):
        asyncio.run(live._stream_screen(session, SimpleNamespace(Blob=dict)))
    session.send_realtime_input.assert_not_awaited()


def test_static_screen_skips_duplicate_uploads_but_sends_changes():
    live = GeminiLiveVoice("test", "", Mock(), share_screen=True)
    async def send(video):
        if video["data"] == b"changed":
            live.stop()
    session = SimpleNamespace(send_realtime_input=AsyncMock(side_effect=send))
    with patch.object(live, "_screen_jpeg", side_effect=[b"slide", b"slide", b"changed"]), patch(
            "realtime_voice.asyncio.sleep", new_callable=AsyncMock):
        asyncio.run(live._stream_screen(session, SimpleNamespace(Blob=dict)))
    assert [call.kwargs["video"]["data"] for call in session.send_realtime_input.await_args_list] == [
        b"slide", b"changed"]


def test_call_capture_downmixes_and_releases_device_on_stop():
    live = GeminiLiveVoice("test", "", Mock(), share_screen=True, call_audio=True)
    pa = MagicMock()
    audio = pa.PyAudio.return_value.__enter__.return_value
    audio.get_default_wasapi_loopback.return_value = {
        "name": "headphones", "index": 4, "defaultSampleRate": 48000, "maxInputChannels": 2}
    stream = audio.open.return_value
    stream.get_read_available.return_value = 4800
    stream.read.return_value = b"\x02\x00\x04\x00" * 4800
    session = SimpleNamespace(send_realtime_input=AsyncMock(side_effect=lambda **_: live.stop()))
    with patch.dict("sys.modules", pyaudiowpatch=pa, sounddevice=None), patch("call_recording.CallRecording") as recording:
        asyncio.run(live._capture_call(session, SimpleNamespace(Blob=dict)))
    recording.return_value.write_audio.assert_called_once_with(b"\x03\x00" * 4800)
    recording.return_value.finish.assert_called_once_with()
    session.send_realtime_input.assert_awaited_once_with(audio={
        "data": b"\x03\x00" * 4800, "mime_type": "audio/pcm;rate=48000"})
    stream.close.assert_called_once_with()
    audio.open.assert_called_once_with(format=pa.paInt16, channels=2, rate=48000,
                                       input=True, input_device_index=4, frames_per_buffer=4800)
    pa.PyAudio.return_value.__exit__.assert_called_once()
