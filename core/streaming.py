"""Cancellable model requests and streamed text and tool responses."""

import re
import threading

from routing import InputLimitError, candidates, classify_error, should_fallback


class Cancelled(Exception):
    def __init__(self, answer="", reasoning="", label=""):
        super().__init__("Cancelled")
        self.answer = answer
        self.reasoning = reasoning
        self.label = label


class AllFailed(RuntimeError):
    pass


class CancelToken:
    """Set by the Stop button. Also closes any open network stream (best effort)."""

    def __init__(self):
        self._ev = threading.Event()
        self._closers = []
        self._lock = threading.Lock()

    def is_set(self):
        return self._ev.is_set()

    def wait(self, seconds):
        return self._ev.wait(seconds)

    def register(self, fn):
        with self._lock:
            if not self._ev.is_set():
                self._closers.append(fn)
                return
        try:
            fn()
        except Exception:
            pass

    def unregister(self, fn):
        with self._lock:
            if fn in self._closers:
                self._closers.remove(fn)

    def cancel(self):
        with self._lock:
            self._ev.set()
            closers, self._closers = self._closers, []
        for fn in closers:
            try:
                fn()
            except Exception:
                pass


class ThinkSplitter:
    """Separates <think>...</think> text from the visible answer while streaming."""
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.buf = ""
        self.in_think = False
        self.saw_open = False

    def _put(self, text, vis, think):
        if self.in_think:
            return vis, think + text
        return vis + text, think

    def feed(self, s):
        if not self.buf and "<" not in s:
            return self._put(s, "", "")
        self.buf += s
        vis, think = "", ""
        while True:
            tag = self.CLOSE if self.in_think else self.OPEN
            idx = self.buf.find(tag)
            if idx >= 0:
                vis, think = self._put(self.buf[:idx], vis, think)
                self.buf = self.buf[idx + len(tag):]
                if not self.in_think:
                    self.saw_open = True
                self.in_think = not self.in_think
                continue
            keep = 0
            for k in range(min(len(tag) - 1, len(self.buf)), 0, -1):
                if tag.startswith(self.buf[-k:]):
                    keep = k
                    break
            cut = len(self.buf) - keep
            vis, think = self._put(self.buf[:cut], vis, think)
            self.buf = self.buf[cut:]
            return vis, think

    def flush(self):
        rest, self.buf = self.buf, ""
        if self.in_think:
            return "", rest
        return rest, ""


def _reasoning_of(obj):
    r = getattr(obj, "reasoning_content", None) or getattr(obj, "reasoning", None)
    return r if isinstance(r, str) else ""


def _split_closing_only(answer, saw_open):
    """Some local R1 builds output reasoning followed by </think> with no opening tag."""
    if not saw_open and "</think>" in answer:
        head, _, tail = answer.partition("</think>")
        return tail.strip(), head.strip()
    return answer.strip(), ""


def _complete_once(client, model_id, messages, token, on_delta, **options):
    r = client.chat.completions.create(model=model_id, messages=messages, **options)
    if token.is_set():
        raise Cancelled()
    if not r.choices:
        raise RuntimeError("the model returned an empty answer")
    msg = r.choices[0].message
    reasoning = _reasoning_of(msg).strip()
    calls = getattr(msg, "tool_calls", None)
    if options.get("tools") and calls:
        if len(calls) != 1 or calls[0].function.name != "cherry_action":
            raise ValueError("Expected one cherry_action tool call.")
        # Source code inside arguments may contain literal <think> tags.
        return calls[0].function.arguments or "", reasoning
    sp = ThinkSplitter()
    vis, th = sp.feed(msg.content or "")
    v2, t2 = sp.flush()
    vis, th = vis + v2, th + t2
    vis, extra = _split_closing_only(vis, sp.saw_open)
    reasoning = "\n".join(x for x in (reasoning, th.strip(), extra) if x)
    if on_delta:
        if reasoning:
            on_delta("reasoning", reasoning)
        if vis:
            on_delta("answer", vis)
    return vis, reasoning


def _rejects_streaming(error):
    """Only explicit incompatibility warrants resending a prompt without streaming."""
    if getattr(error, "status_code", None) not in (None, 400, 422, 501):
        return False
    text = str(error).lower()
    return bool(re.search(r"\bstream(?:ing)?\b", text) and
                re.search(r"unsupported|not supported|does not support|unexpected keyword|"
                          r"not implemented|only supports non-streaming|must be false", text))


def stream_completion(client, model_id, messages, token, on_delta=None, **options):
    """Return (answer, reasoning). Raises Cancelled (with partial text) if stopped."""
    def emit(kind, text):
        if on_delta and text:
            on_delta(kind, text)

    # Retry only during setup. Once a stream is open, replaying it could
    # duplicate an answer or mix fragments of different tool calls.
    for attempt in range(2):
        if token.is_set():
            raise Cancelled()
        try:
            stream = client.chat.completions.create(model=model_id, messages=messages, stream=True, **options)
            break
        except Exception as exc:
            if token.is_set():
                raise Cancelled() from exc
            if _rejects_streaming(exc):
                return _complete_once(client, model_id, messages, token, on_delta, **options)
            if attempt or getattr(exc, "status_code", None) not in (502, 503):
                raise
            # A provider-requested pause can exceed the response deadline.
            # Let routing use the next model instead of retrying too soon.
            headers = getattr(getattr(exc, "response", None), "headers", {})
            if headers.get("retry-after"):
                raise
            if token.wait(1):
                raise Cancelled() from exc

    answer, reasoning = [], []
    tool_arguments, tool_name = [], []
    splitter = ThinkSplitter()
    token.register(stream.close)
    try:
        for chunk in stream:
            if token.is_set():
                break
            if not getattr(chunk, "choices", None):
                continue
            delta = chunk.choices[0].delta
            if delta is None:
                continue
            if options.get("tools"):
                for call in getattr(delta, "tool_calls", None) or []:
                    if call.index != 0:
                        raise ValueError("Expected one action per Work step.")
                    function = call.function
                    if function:
                        if function.name:
                            tool_name.append(function.name)
                        if function.arguments:
                            tool_arguments.append(function.arguments)
                            emit("activity", "Receiving tool arguments")
            r = _reasoning_of(delta)
            if r:
                reasoning.append(r)
                emit("reasoning", r)
            c = getattr(delta, "content", None) or ""
            if c:
                vis, th = splitter.feed(c)
                if th:
                    reasoning.append(th)
                    emit("reasoning", th)
                if vis:
                    answer.append(vis)
                    emit("answer", vis)
    except Exception:
        if not token.is_set():
            raise
    finally:
        token.unregister(stream.close)
        try:
            stream.close()
        except Exception:
            pass

    vis, th = splitter.flush()
    if vis:
        answer.append(vis)
        emit("answer", vis)
    if th:
        reasoning.append(th)
        emit("reasoning", th)

    if token.is_set():
        raise Cancelled("".join(answer).strip(), "".join(reasoning).strip())

    if tool_arguments or tool_name:
        if "".join(tool_name) != "cherry_action":
            raise ValueError("Unexpected Work tool name.")
        return "".join(tool_arguments), "".join(reasoning).strip()
    ans, extra = _split_closing_only("".join(answer), splitter.saw_open)
    reas = "\n".join(x for x in ("".join(reasoning).strip(), extra) if x)
    return ans, reas


def run_chat(order, messages, get_client, token, policy, on_status=None, on_delta=None, gemini_work=None, **options):
    """Try models in `order`. Returns dict(answer, reasoning, label)."""
    errors = []
    last_error = None
    missing_config = set()
    for m in candidates(order, policy):
        if token.is_set():
            raise Cancelled()
        if m["provider"] in missing_config:
            continue
        if on_status:
            on_status(f"Trying {m['label']}...")
        if on_delta:
            on_delta("reset", m["label"])
        try:
            client = get_client(m["provider"])
            if gemini_work is not None and m["provider"] == "gemini" and options.get("tools"):
                ans, reas = gemini_work.complete(client, m["id"], messages, token, options)
            else:
                ans, reas = stream_completion(client, m["id"], messages, token, on_delta, **options)
            if not ans.strip():
                detail = " (reasoning only)" if reas.strip() else ""
                raise RuntimeError("the model returned an empty answer" + detail)
            return {"answer": ans, "reasoning": reas, "label": m["label"]}
        except Cancelled as c:
            c.label = m["label"]
            raise
        except InputLimitError as exc:
            raise AllFailed(str(exc)) from exc
        except Exception as e:
            if token.is_set():
                raise Cancelled(label=m["label"]) from e
            last_error = e
            kind = classify_error(e)
            if kind == "config":
                missing_config.add(m["provider"])
            errors.append(f"{m['label']} [{kind}]: {str(e)[:160]}")
            if on_status:
                on_status(f"Failed - {errors[-1]}")
            if not should_fallback(kind, policy):
                errors.append(f"Fallback is not allowed after '{kind}' errors (see Routing settings).")
                break
    if not errors:
        raise AllFailed("No model is available under the current routing settings.")
    raise AllFailed("All models failed:\n" + "\n".join(errors)) from last_error


def groq_voice_messages(messages, utterance, budget):
    """Keep instructions, the whole spoken question and the newest history that fits."""
    system, current = messages[0], messages[-1]
    content = current["content"]
    if not isinstance(content, str) or not utterance:
        return messages
    remaining = max(0, budget - len(system["content"].encode()) - len(utterance.encode()))
    if len(content.encode()) > remaining + len(utterance.encode()):
        # Document plugins may insert excerpts on either side of the spoken question.
        before, _, after = content.partition(utterance)
        context = (before + after).encode()[:remaining].decode(errors="ignore")
        current = dict(current, content=context + "\n[Context shortened for voice]\n" + utterance)
        remaining = 0
    else:
        remaining -= max(0, len(content.encode()) - len(utterance.encode()))
    history = []
    for msg in reversed(messages[1:-1]):
        if not isinstance(msg["content"], str):
            break
        remaining -= len(msg["content"].encode()) + 16
        if remaining < 0:
            break
        history.append(msg)
    return [system, *reversed(history), current]


def run_groq_voice_chat(order, messages, utterance, get_client, token, policy, on_status, on_delta):
    request = groq_voice_messages(messages, utterance, 12000)
    for limit in (768, 384):
        try:
            return run_chat(order, request, get_client, token, policy, on_status, on_delta,
                            max_completion_tokens=limit)
        except AllFailed as exc:
            if getattr(exc.__cause__, "status_code", None) != 413:
                raise
            if token.is_set():
                raise Cancelled() from exc
            if limit == 384:
                raise AllFailed("Groq's token allowance is too small for this voice turn. "
                                "Try a shorter question or reduce attached documents and workspace context.") from exc
            request = groq_voice_messages(messages, utterance, 3000)
            on_status("Groq rejected the request size. Retrying with a smaller voice budget…")
