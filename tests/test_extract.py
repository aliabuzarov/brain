import shutil

import pytest

from brain.extract import extract, file_type, format_location


def locs(segs):
    return [(s.kind, s.start, s.end, s.heading) for s in segs]


def test_pdf_pages_and_toc_headings(docs):
    segs = extract(docs / "calc.pdf")
    assert locs(segs) == [("page", 1, 1, "Limits"), ("page", 2, 2, "Derivatives"), ("page", 3, 3, "Integrals")]
    assert "Zəncir qaydası" in segs[1].text


def test_pptx_slides_titles_notes_tables(docs):
    segs = extract(docs / "slides.pptx")
    assert locs(segs) == [("slide", 1, 1, "Chain Rule"), ("slide", 2, 2, "SQL Joins")]
    assert "zone | fare" in segs[0].text
    assert "Notes: remember outer joins" in segs[1].text


def test_docx_headings_and_tables(docs):
    segs = extract(docs / "notes.docx")
    by_text = {s.text: s.heading for s in segs}
    assert by_text["BakuKart fare table schema."] == "Database design"
    assert by_text["card_id | balance"] == "Database design"
    assert by_text["Azərbaycan dilində qeyd."] == "Qeydlər"


def test_markdown_lines_headings_and_fences(docs):
    segs = extract(docs / "readme.md")
    assert locs(segs) == [("line", 1, 2, "Title"), ("line", 4, 4, "Title"),
                          ("line", 6, 10, "Title"), ("line", 11, 12, "Sub")]
    assert "# not a heading" in segs[2].text


def test_txt_paragraphs(docs):
    assert locs(extract(docs / "plain.txt")) == [("line", 1, 2, None), ("line", 4, 4, None)]


def test_python_split_by_def_and_class(docs):
    segs = extract(docs / "mod.py")
    assert locs(segs) == [
        ("line", 1, 3, None),
        ("line", 4, 8, "def foo"),          # decorator included
        ("line", 9, 9, "class Bar"),
        ("line", 10, 13, "class Bar › def m"),
        ("line", 14, 15, None),             # __main__ block not attributed to Bar.m
    ]


def test_cpp_heuristic_blocks(docs):
    segs = extract(docs / "prog.cpp")
    assert [(s.start, s.end, s.heading) for s in segs] == [
        (1, 2, None), (3, 7, "int add(int a, int b)"), (8, 10, "struct P")]


def test_ipynb_cells(docs):
    segs = extract(docs / "nb.ipynb")
    assert locs(segs) == [("cell", 1, 1, "Analysis"), ("cell", 2, 2, "Analysis")]


def test_file_types_and_locations(tmp_path):
    assert file_type(tmp_path / "a.PDF") == "pdf"
    assert file_type(tmp_path / "a.rs") == "code"
    assert file_type(tmp_path / "a.png") == "image"  # indexed only when ocr = true
    assert file_type(tmp_path / "a.gif") is None
    assert format_location("page", 42, 42) == "p. 42"
    assert format_location("line", 10, 40) == "lines 10–40"
    assert format_location("slide", 7, 7) == "slide 7"


@pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract not installed")
def test_ocr_scanned_pdf_page(tmp_path):
    import pymupdf

    # render text to an image, then make a PDF that contains only that image (a "scan")
    src = pymupdf.open()
    src.new_page().insert_text((72, 120), "Integration by parts formula", fontsize=28)
    png = src[0].get_pixmap(dpi=150).tobytes("png")
    scan = pymupdf.open()
    scan.new_page().insert_image(scan[0].rect, stream=png)
    scan.save(tmp_path / "scan.pdf")

    assert extract(tmp_path / "scan.pdf") == []  # no text layer
    (seg,) = extract(tmp_path / "scan.pdf", ocr=True)
    assert "Integration by parts" in seg.text and seg.start == 1
