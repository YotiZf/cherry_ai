"""Keep Gemini's signed tool exchanges in memory, separate from portable Work history."""
from copy import deepcopy
import json

from work_capabilities import ACTION_TOOL, parse_action


class InvalidAction(ValueError):
    pass


def action_tool():
    tool = deepcopy(ACTION_TOOL)
    props = tool["function"]["parameters"]["properties"]
    for kind, fields in (
        ("string", "question kind request reason app browser prompt term since until role location"),
        ("integer", "offset limit"),
        ("boolean", "continue_task needs_execution incomplete recursive"),
    ):
        props.update({name: {"type": kind} for name in fields.split()})
    props["changes"]["items"]["properties"] = {
        name: {"type": "string"} for name in ("action", "path", "content")}
    return tool


class GeminiWork:
    def __init__(self):
        self.calls = {}

    def history(self, messages):
        wire = list(messages)
        for index, call in self.calls.items():
            if index + 1 >= len(messages):
                continue
            action, result = messages[index:index + 2]
            if action["role"] != "assistant" or result["role"] != "user":
                continue
            # The capability test re-serializes JSON. Never pair a stale signature
            # with a different action, including after history compaction.
            try:
                args = json.loads(call["function"]["arguments"])
                if json.loads(action["content"]) != args:
                    continue
            except (TypeError, ValueError):
                continue
            content = result["content"]
            if args["tool"] == "ask_user":
                content = json.dumps({"user_reply": content})
            elif isinstance(content, str) and content.startswith("Tool result: "):
                content = content.removeprefix("Tool result: ")
            else:
                continue
            wire[index] = {"role": "assistant", "tool_calls": [call]}
            wire[index + 1] = {"role": "tool", "tool_call_id": call["id"], "content": content}
        return wire

    def complete(self, client, model, messages, token, options):
        import streaming
        wire = self.history(messages)
        options = dict(options, tools=[action_tool()])
        for attempt in range(2):
            if token.is_set():
                raise streaming.Cancelled()
            try:
                # Whole calls preserve extra_content (including thought signatures)
                # and avoid interpreting Gemini's streamed indexes as action counts.
                reply = client.chat.completions.create(model=model, messages=wire, stream=False, **options)
            except Exception as exc:
                if attempt or getattr(exc, "status_code", None) != 503:
                    raise
                if token.wait(1):
                    raise streaming.Cancelled()
                continue
            if token.is_set():
                raise streaming.Cancelled()
            calls = reply.choices[0].message.tool_calls if reply.choices else None
            if not calls or len(calls) != 1:
                if attempt:
                    raise InvalidAction("Gemini must return exactly one Work action.")
                wire = [*wire, {"role": "user", "content":
                    "No actions ran. Call cherry_action exactly once for the next step. Wait for its result."}]
                continue
            call = calls[0]
            if not call.id or call.function.name != "cherry_action":
                raise InvalidAction("Unexpected Gemini tool call.")
            raw = call.function.arguments
            try:
                parse_action(raw)
            except (ValueError, AttributeError, TypeError) as exc:
                raise InvalidAction("Invalid Gemini action arguments.") from exc
            self.calls[len(messages)] = call.model_dump(exclude_none=True)
            return raw, ""
