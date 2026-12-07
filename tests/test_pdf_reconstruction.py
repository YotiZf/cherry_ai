import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
pdf = pytest.importorskip("pymupdf")
from pdf_reconstruction import MODES, export, open_source, page_range, scan_page


def test_reconstruction_modes(tmp_path, monkeypatch):
    from PIL import Image, ImageDraw
    from docx import Document
    import pdf_reconstruction

    scan = tmp_path / "paper.tiff"
    image = Image.new("RGB", (800, 900), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 45), "BRCA1 at 3.14 mg", fill="black")
    draw.text((430, 45), "Table 1   95%", fill="black")
    draw.rectangle((430, 75, 710, 155), outline="black")
    draw.line((540, 75, 540, 155), fill="black")
    draw.text((40, 240), "Equation: x^2 + y^2", fill="black")
    draw.ellipse((430, 240, 560, 370), outline="black", width=4)
    draw.text((430, 386), "Figure 1", fill="black")
    draw.text((40, 760), "References DOI: 10.1/example", fill="black")
    image.save(scan)
    regions = [(40, 45, 205, 62, "BRCA1 at 3.14 mg", .99),
               (430, 45, 575, 62, "Table 1 95%", .98),
               (40, 240, 230, 257, "x² + y²", .68),
               (430, 386, 510, 403, "Figure 1", .98),
               (40, 760, 315, 777, "DOI: 10.1/example", .98)]

    def ocr(rendered, _):
        sx, sy = rendered.width / image.width, rendered.height / image.height
        return [[x0*sx, y0*sy, x1*sx, y1*sy, text, score] for x0,y0,x1,y1,text,score in regions]

    monkeypatch.setattr(pdf_reconstruction, "recognize", ocr)
    with open_source(scan) as source:
        original = source[0].get_pixmap().samples
        info = scan_page(source[0], lambda: None)
        assert info["kind"] == "scanned"
        for mode, suffix in zip(MODES, (".pdf", ".pdf", ".docx")):
            out = tmp_path / (mode + suffix)
            report = export(source, {0: info}, out, mode)
            assert "Low confidence" in report
            if suffix == ".docx":
                doc = Document(out)
                assert any("3.14 mg" in p.text for p in doc.paragraphs)
                assert doc.inline_shapes
            else:
                with pdf.open(out) as rendered:
                    assert rendered[0].search_for("BRCA1")
                    assert "3.14" in rendered[0].get_text()
                    pixels = rendered[0].get_pixmap().samples
                    assert (pixels == original) == (mode == "Searchable PDF")
            with pytest.raises(FileExistsError):
                export(source, {0: info}, out, mode)


def test_native_page_and_ranges():
    with pdf.open() as source:
        source.new_page().insert_text((50, 50), "Native text")
        info = scan_page(source[0], lambda: pytest.fail("Native page should not use OCR"))
        assert info == {"kind": "native", "lines": []}
    assert page_range("1, 3-4", 5) == [0, 2, 3]
    with pytest.raises(ValueError):
        page_range("2-9", 5)
