"""Read public page controls and prepare approved same-site search links."""
import re
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup


def _web_address(base, href):
    try:
        target = urlsplit(urljoin(base, href))
        if (target.scheme in ("https", "http") and target.hostname and target.username is None
                and len(target.geturl()) <= 1024 and "\\" not in target.netloc):
            return target
    except ValueError:
        pass
    return None


def _caption(tag):
    return " ".join(tag.stripped_strings)[:100] or tag.get("aria-label", "")[:100]


def _fields(form):
    fields = []
    for field in form.find_all(["input", "select", "textarea"]):
        kind = field.get("type", "text").lower() if field.name == "input" else field.name
        if kind in {"hidden", "password", "submit", "reset", "button", "image"} or field.has_attr("disabled"):
            continue
        label = field.find_parent("label")
        if not label and field.get("id"):
            label = form.find("label", attrs={"for": field["id"]})
        name = field.get("name", "")[:100]
        caption = _caption(label) if label else field.get("aria-label") or field.get("placeholder") or name
        item = {"type": kind, "label": caption[:100], "name": name}
        if kind == "select":
            item["options"] = [_caption(option) for option in field.find_all("option", limit=12)]
        fields.append(item)
        if len(fields) >= 20:
            break
    return fields


def _read_page(url, token):
    from plugins.cerry_web_reader import fetch_page
    final, mime, body = fetch_page(url)
    if token.is_set():
        raise InterruptedError("Task stopped.")
    if "html" not in mime:
        raise ValueError("Choose a public HTML page to inspect.")
    return final, BeautifulSoup(body, "html.parser")


def inspect_page(url, token):
    final, page = _read_page(url, token)
    links = []
    for tag in page.find_all("a", href=True, limit=100):
        href = tag["href"].strip()
        if not href or href.startswith("#"):
            continue
        target = _web_address(final, href)
        if target and _caption(tag):
            links.append({"label": _caption(tag), "url": target.geturl()})
            if len(links) == 20:
                break
    forms = []
    for form in page.find_all("form", limit=8):
        fields = _fields(form)
        if fields:
            forms.append({"fields": fields, "method": form.get("method", "get").lower()})
    return {"url": final, "links": links, "forms": forms}


def search_address(url, query, token):
    """Only GET search fields on the same origin. Ignore all other controls and defaults."""
    if not isinstance(query, str) or not query.strip() or len(query) > 400:
        raise ValueError("Supply a query of 1–400 characters.")
    final, page = _read_page(url, token)
    origin = urlsplit(final)
    for form in page.find_all("form", limit=8):
        if form.get("method", "get").lower() != "get":
            continue
        target = _web_address(final, form.get("action") or final)
        if not target or (target.scheme, target.netloc) != (origin.scheme, origin.netloc):
            continue
        for field in _fields(form):
            name = field["name"]
            if (field["type"] in {"search", "text"} and re.fullmatch(r"q|s|query|search|search_query", name, re.I)
                    and (field["type"] == "search" or form.get("role") == "search" or "search" in target.path.lower())):
                return urlunsplit((target.scheme, target.netloc, target.path, urlencode({name: query.strip()}), ""))
    raise ValueError("No compatible on-site GET search form found. Try the public search tool instead.")
