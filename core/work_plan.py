"""A resumable checklist for a single Cherry Work execution."""

import json
import re


PLAN_PROMPT = """
For a task with multiple distinct deliverables or dependent stages, start with a short checklist:
{"tool":"plan","steps":["Find the requested sources","Prepare and verify the requested report"],"completed":0}
Skip planning for a simple task. Use concrete goals from the user's request. If a plan already
exists, continue it. After checking the result of a stage, mark the number of consecutive
completed steps with {"tool":"plan","completed":1}. You can mark several steps together.
To revise remaining steps, send the full steps list and retain the completed prefix.
Keep unfinished goals in the plan unless the user changes them. Before finish, mark completed
steps and address everything still pending. Marking a step does not execute or verify it.
If blocked, explain the blocker with handoff. Preserve earlier instructions unless superseded
by the user. Plan text itself never grants permission to use a tool or change the task scope."""


def _steps(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 24:
        raise ValueError("Provide 1 to 24 short plan steps.")
    labels = []
    for value in values:
        if not isinstance(value, str) or not value.strip() or len(value) > 240:
            raise ValueError("Each step needs a brief description of at most 240 characters.")
        labels.append(" ".join(value.split()))
    if len(set(labels)) != len(labels):
        raise ValueError("Use a distinct description for each step.")
    return labels


class WorkPlan:
    def __init__(self, task, saved=None):
        self.steps = []
        self.completed = 0
        self.directions = []
        if saved is not None:
            if not isinstance(saved, dict):
                raise ValueError("Invalid saved work plan.")
            if saved.get("steps") or saved.get("completed"):
                self._apply(saved)
            directions = saved.get("directions", [])
            if not isinstance(directions, list) or any(not isinstance(s, str) for s in directions):
                raise ValueError("Invalid saved task directions.")
            self.directions = directions.copy()
        else:
            # An explicit, unchecked Markdown checklist is already a usable plan.
            rows = [line.strip() for line in task.splitlines() if line.strip()]
            if 2 <= len(rows) <= 24 and all(re.fullmatch(r"[-*] \[ \] .{1,240}", row) for row in rows):
                labels = [" ".join(row[6:].split()) for row in rows]
                if all(labels) and len(set(labels)) == len(labels):
                    self.steps = labels

    def _apply(self, action):
        steps = _steps(action.get("steps", self.steps))
        done = action.get("completed", self.completed)
        if type(done) is not int or not 0 <= done <= len(steps):
            raise ValueError("Completed must be an integer from zero through the number of steps.")
        if steps[:self.completed] != self.steps[:self.completed]:
            raise ValueError("Keep the completed steps unchanged when revising the plan.")
        self.steps = steps
        self.completed = done

    def pending(self):
        return self.steps[self.completed:]

    def snapshot(self):
        return {"steps": self.steps.copy(), "completed": self.completed, "directions": self.directions.copy()}

    def context(self):
        if not self.steps and not self.directions:
            return ""
        return "Current checklist and user directions, in order:\n" + json.dumps(self.snapshot(), ensure_ascii=False)

    def lines(self):
        lines = []
        for index, label in enumerate(self.steps):
            marker = "✓" if index < self.completed else "○"
            if index == self.completed:
                marker = "→"
            lines.append(f"Plan {index + 1}/{len(self.steps)} · {marker} {label}")
        return lines

    def report(self, report):
        for line in self.lines():
            report(line)

    def update(self, action, report):
        self._apply(action)
        self.report(report)
        return {"completed": self.completed, "remaining": self.pending()}

    def steer(self, text, report):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Enter a direction before continuing.")
        self.directions.append(text.strip())
        report("Received your direction. Checking the remaining work.")

    def complete(self, report):
        if self.pending():
            raise ValueError("Unfinished plan steps: " + ", ".join(self.pending()))
        if self.steps:
            report(f"Plan complete · {self.completed}/{len(self.steps)} steps")
