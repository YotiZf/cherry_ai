"""Page-based reconstruction. OCR coordinates are in rendered image pixels."""
import io
import json
import re
from pathlib import Path


MODES = ("Searchable PDF", "Clean PDF", "Editable DOCX")


def page_range(spec, count):
    if not spec.strip():
        return list(range(count))
    pages = set()
    for part in spec.split(","):
        match = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", part)
        if not match:
            raise ValueError("Enter page numbers or ranges, such as 1, 3-5.")
        first, last = int(match[1]), int(match[2] or match[1])
        if not 1 <= first <= last <= count:
            raise ValueError(f"Page range must be within 1–{count}.")
        pages.update(range(first - 1, last))
    return sorted(pages)


def open_source(path):
    try:
        import pymupdf as pdf
    except ImportError as exc:
        raise RuntimeError("Install PyMuPDF with python -m pip install PyMuPDF.") from exc
    if Path(path).suffix.lower() == ".pdf":
        return pdf.open(path)
    from PIL import Image, ImageSequence, ImageOps
    result = pdf.open()
    with Image.open(path) as image:
        for frame in ImageSequence.Iterator(image):
            frame = ImageOps.exif_transpose(frame).convert("RGB")
            buffer = io.BytesIO()
            frame.save(buffer, format="PNG")
            page = result.new_page(width=frame.width * .5, height=frame.height * .5)
            page.insert_image(page.rect, stream=buffer.getvalue())
    return result


def page_image(page):
    from PIL import Image
    scale = min(3, 3800 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=__import__("pymupdf").Matrix(scale, scale), alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def recognize(image, engine):
    if engine.name.startswith("tesseract"):
        api = engine._eng
        data = api.image_to_data(image, lang=engine._lang, output_type=api.Output.DICT, timeout=90)
        groups = {}
        for i, word in enumerate(data["text"]):
            if word.strip():
                key = tuple(data[k][i] for k in ("block_num", "par_num", "line_num"))
                x, y = data["left"][i], data["top"][i]
                groups.setdefault(key, []).append((x, y, x + data["width"][i], y + data["height"][i],
                                                   word, float(data["conf"][i]) / 100))
        return [[min(w[0] for w in words), min(w[1] for w in words), max(w[2] for w in words),
                 max(w[3] for w in words), " ".join(w[4] for w in words), min(w[5] for w in words)]
                for words in groups.values()]
    import numpy as np
    result, _ = engine._eng(np.asarray(image))
    return [[min(x for x, _ in box), min(y for _, y in box), max(x for x, _ in box),
             max(y for _, y in box), text, float(score)] for box, text, score in (result or [])]


def scan_page(page, engine_factory):
    import pymupdf as pdf
    from PIL import ImageOps
    image = page_image(page)
    native = [pdf.Rect(line["bbox"]) * page.rotation_matrix for block in page.get_text("dict", flags=0)["blocks"]
              for line in block.get("lines", []) if any(s["text"].strip() for s in line["spans"])]
    pictures = page.get_image_info()
    kind = "mixed" if native and pictures else "native" if native else "scanned"
    lines = []
    if kind != "native":
        engine = engine_factory()
        lines = recognize(image, engine)
        if not lines or any(line[5] < .65 for line in lines):
            retry = recognize(ImageOps.autocontrast(ImageOps.grayscale(image)).convert("RGB"), engine)
            def confidence(items):
                total = sum(len(item[4]) for item in items)
                return sum(len(item[4]) * item[5] for item in items) / total if total else 0
            if confidence(retry) > confidence(lines) and len(retry) >= len(lines):
                lines = retry
        sx, sy = page.rect.width / image.width, page.rect.height / image.height
        lines = [[float(x0 * sx), float(y0 * sy), float(x1 * sx), float(y1 * sy), text, score]
                 for x0, y0, x1, y1, text, score in lines]
        lines = [line for line in lines if not any(
            (pdf.Rect(line[:4]) & box).get_area() > .35 * pdf.Rect(line[:4]).get_area() for box in native)]
    return {"kind": kind, "lines": lines}


def reconstructed_page(source, index, info, mode, scientific):
    import pymupdf as pdf
    result = pdf.open()
    result.insert_pdf(source, from_page=index, to_page=index)
    page = result[0]
    page.remove_rotation()
    font = pdf.Font("cjk")
    page.insert_font(fontname="china-s")
    for x0, y0, x1, y1, text, confidence in info["lines"]:
        box = pdf.Rect(x0, y0, x1, y1) & page.rect
        if not text.strip() or box.is_empty:
            continue
        visible = mode == "Clean PDF" and confidence >= .85 and not scientific
        size = min(box.height * .78, box.width / max(font.text_length(text, fontsize=1), .01))
        if visible:
            page.draw_rect(box, color=None, fill=(1, 1, 1), overlay=True)
        page.insert_text((box.x0, box.y1 - size * .15), text, fontsize=max(size, .1),
                         fontname="china-s", render_mode=0 if visible else 3, overlay=True)
    return result


def export(source, scans, destination, mode, scientific=False, before_page=lambda: None):
    import pymupdf as pdf
    from collections import Counter
    destination = Path(destination)
    report = []
    output = pdf.open()
    try:
        for index, info in scans.items():
            before_page()
            with reconstructed_page(source, index, info, mode, scientific) as rendered:
                actual = rendered[0].get_text()
                expected = source[index].get_text() + "\n" + "\n".join(line[4] for line in info["lines"])
                missing = Counter(re.findall(r"\w+", expected.casefold())) - Counter(re.findall(r"\w+", actual.casefold()))
                rendered[0].get_pixmap(matrix=pdf.Matrix(.35, .35))
                issues = [f"Low confidence at ({x:.0f}, {y:.0f}): {text}"
                          for x, y, _, _, text, score in info["lines"] if score < .85]
                if missing:
                    issues.append("Text extraction mismatch: " + ", ".join(list(missing.elements())[:20]))
                if not actual.strip():
                    issues.append("No selectable text was verified.")
                numbers = lambda text: Counter(re.findall(r"\d+(?:[.,]\d+)*", text))
                if numbers(expected) != numbers(actual):
                    issues.append("Extracted numbers differ from the native and OCR input. Review this page.")
                report.append(f"Page {index+1} ({info['kind']}): " + ("\n".join(issues) or "Rendered and text extraction checked."))
                output.insert_pdf(rendered)
        with destination.open("xb") as target:
            try:
                if mode == "Editable DOCX":
                    from docx import Document
                    from docx.shared import Inches
                    doc = Document()
                    for i, (index, info) in enumerate(scans.items()):
                        before_page()
                        if i:
                            doc.add_page_break()
                        doc.add_picture(io.BytesIO(source[index].get_pixmap(matrix=pdf.Matrix(2, 2)).tobytes("png")),
                                        width=Inches(5.5))
                        for block in source[index].get_text("dict", flags=0, sort=True)["blocks"]:
                            for line in block.get("lines", []):
                                paragraph = doc.add_paragraph()
                                for span in line["spans"]:
                                    run = paragraph.add_run(span["text"])
                                    run.bold = bool(span["flags"] & 16)
                                    run.italic = bool(span["flags"] & 2)
                                    run.font.superscript = bool(span["flags"] & 1)
                        for _, _, _, _, text, _ in info["lines"]:
                            if text.strip():
                                doc.add_paragraph(text)
                    doc.save(target)
                else:
                    target.write(output.tobytes(garbage=4, deflate=True))
            except Exception:
                target.close()
                destination.unlink()
                raise
    finally:
        output.close()
    if mode == "Editable DOCX":
        report.insert(0, "Text checks apply to the intermediate PDF. DOCX layout was not rendered or verified.")
    report.append("Checks performed: page rendering, text extraction and OCR confidence. "
                  "Figure fidelity, table structure, reading order, overlap and semantic accuracy require review.")
    return "\n\n".join(report)
