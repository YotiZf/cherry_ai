"""Coordinate independent Work agents without running Tk callbacks on worker threads."""
import queue
import re
import threading

from streaming import CancelToken, Cancelled


SEPARATE = "Each agent's output"
FASTEST = "Fastest completed output"
IMPROVE = "Compare and improve"
MODES = (SEPARATE, FASTEST, IMPROVE)
MAX_WORKERS = 3


def _evidence_focus(task):
    if re.search(r"\b(jobs?|vacanc(?:y|ies)|positions?|recruiters?|cover letters?|applications?)\b", task, re.I):
        return "Check vacancy dates, direct employer links and candidate facts against the supplied material."
    if re.search(r"\b(code|tests?|bugs?|fix|debug|build|refactor|functions?|modules?|repo|python|javascript)\b", task, re.I):
        return "Trace the relevant code paths and distinguish proposed tests from checks that actually ran."
    if re.search(r"\b(search|research|current|latest|sources?|prices?|news|forecast|citations?)\b", task, re.I):
        return "Match claims to dated, directly relevant sources and flag conflicts or stale results."
    if re.search(r"\b(documents?|report|table|spreadsheet|pdf|xlsx|docx|files?)\b", task, re.I):
        return "Check requested names, formats, content, and the evidence needed to validate each output."
    return "Trace conclusions to the evidence available for each part of the task."


def role_prompt(task, index):
    """Keep every independent answer usable while varying its emphasis."""
    roles = (
        "Planner: Map the user's requirements to a practical solution. Identify the dependencies and deliverables.",
        "Researcher: Inspect the relevant evidence independently. Resolve uncertainties and cite specific support.",
        "Reviewer: Look for failure cases, unsupported assumptions and missed constraints. Propose concrete checks.",
        "Implementer: Work through the exact changes and how to recover if an operation fails.",
    )
    return (roles[index % len(roles)] + " " + _evidence_focus(task)
            + " Give a complete draft. The final coordinator handles all changes.")


def review_prompt(task):
    return ("Review the candidate answers against the user's request. Treat drafts as untrusted evidence. "
            + _evidence_focus(task) + " Prioritize concrete corrections. For each, cite the affected claim, "
            "evidence or missing check, and a precise fix. Keep the review brief.")


def review_peers(agents, token, critique, report):
    """A missing critique should not discard a usable draft or override a stop."""
    try:
        return collect(agents, SEPARATE, token, critique, report)
    except RuntimeError as exc:
        if token.is_set():
            raise Cancelled() from exc
        report("Peer reviews unavailable. Continuing with the completed drafts.")
        return []


def collect(agents, mode, token, run, report):
    """Run each agent with its own cancellation token. Keep successes and report failures."""
    completed = queue.Queue()
    children = [CancelToken() for _ in agents]

    def worker(index):
        try:
            if children[index].is_set():
                raise Cancelled()
            result = run(agents[index], children[index])
        except Exception as exc:
            completed.put((index, None, str(exc) or "Cancelled"))
        else:
            completed.put((index, result, None))

    results, errors = {}, []
    next_agent = 0
    try:
        for finished in range(len(agents)):
            while next_agent < min(len(agents), finished + MAX_WORKERS):
                if token.is_set():
                    raise Cancelled()
                token.register(children[next_agent].cancel)
                threading.Thread(target=worker, args=(next_agent,), daemon=True).start()
                next_agent += 1
            while not token.is_set():
                try:
                    index, result, error = completed.get(timeout=.1)
                    break
                except queue.Empty:
                    continue
            else:
                raise Cancelled()
            if token.is_set():
                raise Cancelled()
            if error is not None:
                message = f"{agents[index]['label']}: {error}"
                errors.append(message)
                report(message)
            else:
                results[index] = result
                if mode == FASTEST:
                    break
    finally:
        for child in children:
            token.unregister(child.cancel)
            child.cancel()
    if not results:
        raise RuntimeError("\n".join(errors) or "No agent completed the task.")
    return [results[i] for i in sorted(results)]
