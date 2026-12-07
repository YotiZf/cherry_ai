import queue
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "core")]
import streaming
from ai_workspace_voice import App
from routing import RoutingPolicy


class GroqLiveTests(unittest.TestCase):
    def test_oversized_turn_retries_once_with_question_and_instructions(self):
        question = "Was bedeutet das?"
        messages = [{"role": "system", "content": "Use supplied documents only."},
                    {"role": "assistant", "content": "old reply " * 1200},
                    {"role": "user", "content": question + "\n\n---\n" + "evidence " * 1500}]
        rejected = RuntimeError("Payload too large")
        rejected.status_code = 413
        order = [{"label": "Groq", "provider": "groq", "id": "test"}]
        with patch.object(streaming, "stream_completion", side_effect=[rejected, ("Hallo", "")]) as call:
            result = streaming.run_groq_voice_chat(order, messages, question, Mock(),
                streaming.CancelToken(), RoutingPolicy(allow_fallback=False), Mock(), Mock())
        self.assertEqual(result["answer"], "Hallo")
        first, retry = [args.args[2] for args in call.call_args_list]
        self.assertEqual([c.kwargs["max_completion_tokens"] for c in call.call_args_list], [768, 384])
        self.assertLess(len(first[-1]["content"]), 12100)
        self.assertLess(len(str(retry)), len(str(first)))
        self.assertEqual(retry[0], messages[0])
        self.assertTrue(retry[-1]["content"].endswith(question))
        self.assertEqual(len(messages), 3)

    def test_failed_live_turn_resumes_listening(self):
        app = Mock()
        app.q = queue.Queue()
        app.q.put(("fail", "chat", "Rate limited"))
        app.chat = app._reply_chat = {"title": "Live"}
        app.live_dirty = False
        App.poll(app)
        app.end_conversation.assert_not_called()
        app.convo.turn_done.assert_called_once()
        app.flush_convo_pending.assert_called_once()
        app.show.assert_called_once_with("Rate limited")
