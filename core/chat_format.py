"""Recognize copyable blocks and render mathematical notation without invoking a TeX executable."""
import re
from functools import lru_cache


_TOKEN = re.compile(
    r"^[ ]{0,3}(?P<fence>`{3,}|~{3,})(?P<language>[^\n]*)\n"
    r"|(?P<literal>`+[^`\n]+`+)"
    r"|(?<!\\)(?P<math>\\\[|\\\(|\$\$|\$(?![\s$]))", re.MULTILINE)
_END = {r"\[": r"\]", r"\(": r"\)", "$$": "$$", "$": "$"}


def cells(line):
    line = line.strip()
    if "|" not in line:
        return []
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith(r"\|"):
        line = line[:-1]
    return [s.strip().replace(r"\|", "|") for s in re.split(r"(?<!\\)\|", line)]


def table_header(previous, line):
    labels, rules = cells(previous), cells(line)
    if labels and len(labels) == len(rules) and all(re.fullmatch(r":?-{3,}:?", r) for r in rules):
        return labels
    return None


def fence_after(line, fence):
    match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
    if match:
        marker, rest = match.groups()
        if not fence:
            return marker
        if marker.startswith(fence) and not rest.strip():
            return ""
    return fence


_TABULAR = re.compile(r"\\begin\{tabular\}(?:\[[tbc]\])?\s*\{(?:[^{}]|\{[^{}]*\})*\}(.*?)\\end\{tabular\}", re.S)


def latex_rows(source):
    match = _TABULAR.fullmatch(source.strip())
    if not match:
        return []
    body = re.sub(r"\\(?:hline|toprule|midrule|bottomrule)\b", "", match[1])
    rows = []
    for row in re.split(r"\\\\(?:\[[^\]]*\])?", body):
        if row.strip():
            fields = re.split(r"(?<!\\)&", row.strip())
            rows.append([re.sub(r"\\(?:textbf|textit|emph)\{([^{}]*)\}", r"\1", field.strip())
                         .replace(r"\&", "&").replace(r"\%", "%") for field in fields])
    return rows


def table_blocks(text):
    # Handle a standalone tabular environment or one inside a latex/tex fence.
    # Other fenced code blocks remain literal examples.
    plain = []
    lines = text.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        marker = fence_after(lines[i], "")
        if marker:
            end = i + 1
            while end < len(lines) and fence_after(lines[end], marker):
                end += 1
            body = "".join(lines[i+1:end])
            rows = latex_rows(body) if lines[i].strip()[len(marker):].strip().lower() in ("tex", "latex") else []
            stop = min(end + 1, len(lines))
        elif lines[i].lstrip().startswith(r"\begin{tabular}"):
            end = i
            while end < len(lines) and r"\end{tabular}" not in lines[end]:
                end += 1
            stop = min(end + 1, len(lines))
            rows = latex_rows("".join(lines[i:stop]))
            if not rows:
                stop = i + 1
        else:
            rows, stop = [], i + 1
        if rows:
            yield from pipe_blocks("".join(plain))
            plain.clear()
            yield "table", rows
        else:
            plain.extend(lines[i:stop])
        i = stop
    yield from pipe_blocks("".join(plain))


def pipe_blocks(text):
    """Split only real pipe tables out of Markdown, leaving fenced examples intact."""
    lines = text.splitlines(keepends=True)
    start = i = 0
    fence = ""
    while i + 1 < len(lines):
        before = fence
        fence = fence_after(lines[i], fence)
        header = None if before or fence else table_header(lines[i], lines[i + 1])
        if header is None:
            i += 1
            continue
        if i > start:
            yield "text", "".join(lines[start:i])
        rows = [header]
        i += 2
        while i < len(lines) and not fence_after(lines[i], "") and (row := cells(lines[i])):
            rows.append(row)
            i += 1
        yield "table", rows
        start = i
    if start < len(lines):
        yield "text", "".join(lines[start:])


def spans(text):
    """Yield (kind, content, label). Delimiters inside fenced and inline code are literal."""
    start = pos = 0
    while match := _TOKEN.search(text, pos):
        pos = match.end()
        if match["literal"]:
            continue
        label = ""
        if match["fence"]:
            fence = match["fence"]
            close = re.compile(r"^[ ]{0,3}" + re.escape(fence[0]) + "{%d,}" % len(fence)
                               + r"[ \t]*\r?$", re.MULTILINE).search(text, pos)
            label = match["language"].strip()
            body = text[pos:close.start() if close else len(text)]
            kind = "display" if label.lower() in ("math", "latex", "tex") else "code"
            pos = close.end() if close else len(text)
        else:
            opener = match["math"]
            closing = re.escape(_END[opener])
            if opener == "$":
                closing = r"(?<!\s)" + closing + r"(?![\d$])"
            limit = text.find("\n", pos) if opener in ("$", r"\(") else -1
            close = re.compile(r"(?<!\\)" + closing).search(text, pos, len(text) if limit < 0 else limit)
            if not close:
                continue
            body = text[pos:close.start()]
            if opener == "$" and re.search(r"(?<!\\)\$", body):
                continue  # A currency symbol before a separate formula.
            kind = "display" if opener in ("$$", r"\[") else "inline"
            pos = close.end()
        if match.start() > start:
            yield "text", text[start:match.start()], ""
        yield kind, body, label
        start = pos
    if start < len(text):
        yield "text", text[start:], ""


@lru_cache(maxsize=96)
def equation_bitmap(source, color, dpi):
    """Cache successful images and unsupported expressions across chat redraws."""
    if len(source) > 6000:
        return None
    try:
        from matplotlib.mathtext import MathTextParser
        from matplotlib.font_manager import FontProperties
        from PIL import Image
        import numpy as np
        expr = " ".join(source.split())
        parsed = MathTextParser("agg").parse(f"${expr}$", dpi=dpi, prop=FontProperties(size=12))
        mask = Image.fromarray(np.asarray(parsed.image).copy())
        result = Image.new("RGBA", mask.size, color)
        result.putalpha(mask)
        return result
    except (ImportError, ValueError, RuntimeError, OverflowError, RecursionError):
        return None
