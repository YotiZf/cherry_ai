"""Provider quota reporting for Cherry's model manager."""
import re
from urllib.parse import urlsplit


PROVIDER_LINKS = {
    "gemini": "https://aistudio.google.com/rate-limit",
    "groq": "https://console.groq.com/settings/limits",
    "openrouter": "https://openrouter.ai/settings/keys",
    "nvidia": "https://build.nvidia.com/settings/integrations",
}

# Published Groq Free Plan defaults. The organization dashboard is authoritative.
GROQ_FREE = {
    "qwen/qwen3.8-27b": "30 RPM · 1,000 RPD · 8,000 TPM · 200,000 TPD",
    "openai/gpt-oss-120b": "30 RPM · 1,000 RPD · 8,000 TPM · 200,000 TPD",
    "openai/gpt-oss-20b": "30 RPM · 1,000 RPD · 8,000 TPM · 200,000 TPD",
    "openai/gpt-oss-safeguard-20b": "3 RPM · 1,000 RPD · 2,000 TPM · 200,000 TPD",
    "whisper-large-v3": "20 RPM · 2,000 RPD · 7,200 audio seconds/hour · 28,800/day",
    "whisper-large-v3-turbo": "20 RPM · 2,000 RPD · 7,200 audio seconds/hour · 28,800/day",
}


def matches_model(query, provider, model_id, label=""):
    def words(value):
        return re.findall(r"\d+(?:\.\d+)*|[^\W\d_]+", value.casefold())
    available = set(words(f"{provider} {model_id} {label}"))
    return all(word in available for word in words(query))


def parse_gemini_quotas(text):
    """Read model, RPM, TPM, RPD rows copied from a tabular export."""
    rows = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        columns = [field.strip() for field in re.split(r"\t|\|", line.strip().strip("|"))]
        if columns[0].lower() in ("model", "model id"):
            continue
        if len(columns) != 4 or not columns[0]:
            raise ValueError(f"Line {number}: enter Model ID, RPM, TPM, RPD separated by tabs or |.")
        name, *limits = columns
        if not all(re.fullmatch(r"[\d,.]+\s*[kKmMbB]?|[-—]", value) for value in limits):
            raise ValueError(f"Line {number}: enter quota numbers or — for unavailable values.")
        rows[name.casefold().removeprefix("models/")] = limits
    if not rows:
        raise ValueError("Paste at least one model quota row.")
    return rows


def gemini_catalog(key):
    import httpx

    ids, page = [], None
    with httpx.Client(timeout=12, headers={"x-goog-api-key": key}) as client:
        while True:
            response = client.get("https://generativelanguage.googleapis.com/v1beta/models",
                                  params={"pageSize": 1000, **({"pageToken": page} if page else {})})
            response.raise_for_status()
            body = response.json()
            ids.extend(model["name"].removeprefix("models/") for model in body.get("models", []))
            page = body.get("nextPageToken")
            if not page:
                return sorted(set(ids))


def model_quota(provider, model_id, local=False):
    if local:
        return "Local execution. Capacity depends on the local server and hardware."
    if provider == "groq" and model_id in GROQ_FREE:
        return "Published Groq Free Plan: " + GROQ_FREE[model_id]
    if provider == "gemini":
        return "Project-specific API quota. See this model in Google AI Studio Rate limits."
    if provider == "openrouter":
        return "Check key quota below. Upstream provider limits can also apply."
    return "Exact request and token limits are not available here. Check the provider dashboard."


def openrouter_quota(url, key):
    import httpx

    parsed = urlsplit(url)
    if (parsed.scheme, parsed.netloc, parsed.path.rstrip("/")) != ("https", "openrouter.ai", "/api/v1"):
        return []
    try:
        response = httpx.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {key}"},
                             timeout=10)
        response.raise_for_status()
        data = response.json()["data"]
        fields = ("limit", "limit_remaining", "limit_reset", "usage", "usage_daily",
                  "free_requests_remaining", "free_requests_limit")
        return [f"{name.replace('_', ' ')}: {data[name]}" for name in fields if data.get(name) is not None] or [
            "The key endpoint returned no quota counters."]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return ["Could not retrieve OpenRouter key counters."]
