"""Run Cherry Translator with its own dependencies and credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys


def translate(request, policy):
    mode = request["engine"]
    if mode not in ("offline", "groq", "gemini"):
        raise ValueError("Choose a Cherry Translator engine.")
    if mode != "offline" and (policy.local_only or mode not in policy.allowed_providers):
        raise ValueError("Cherry routing blocks this provider. Choose Offline or change Routing settings.")
    folder = Path(__file__).resolve().parents[2] / "translator"
    if not (folder / "translator_core.py").is_file():
        raise ValueError("Cherry Translator is missing. Choose Cherry's selected model.")
    python = Path.home() / "anaconda3/envs/ai_env/python.exe"
    if not python.is_file():
        python = Path(sys.executable)
    env = {k:v for k,v in os.environ.items() if not k.startswith(("GROQ_", "GEMINI_", "GOOGLE_API_KEY"))}
    payload = [request["body"], request.get("src"), request.get("dst"), mode]
    try:
        proc = subprocess.run([str(python), "-I", "-X", "utf8", __file__], cwd=folder,
            input=json.dumps(payload), capture_output=True, encoding="utf-8", env=env,
            timeout=135, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise ValueError("Cherry Translator timed out. Try a shorter selection.") from None
    if proc.returncode:
        raise ValueError("Could not run Cherry Translator. Check its installation.")
    return json.loads(proc.stdout)


if __name__ == "__main__":
    from contextlib import redirect_stdout
    sys.path.insert(0, str(Path.cwd()))
    with redirect_stdout(sys.stderr):
        import translator_core
        try:
            text, engine = translator_core.translate(*json.load(sys.stdin))
            response = {"text": text, "engine": engine}
        except (RuntimeError, ValueError) as exc:
            response = {"error": str(exc)}
    print(json.dumps(response))
