"""Sample documents generated on the fly (no binary fixtures) + isolated config/DB."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """Never touch the real ~/.config/brain or ~/.local/share/brain in tests."""
    import brain.config as config

    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "cfg/config.toml")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "run").mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))  # search results files


@pytest.fixture
def docs(tmp_path) -> Path:
    import docx
    import pymupdf
    from pptx import Presentation
    from pptx.util import Inches

    d = tmp_path / "docs"
    d.mkdir()

    pdf = pymupdf.open()
    for i, body in enumerate(["Introduction to limits.", "Zəncir qaydası: (f∘g)'(x) = f'(g(x))·g'(x).",
                              "Integration by parts."], start=1):
        pdf.new_page().insert_htmlbox((72, 72, 520, 300), f"<p>Page {i}</p><p>{body}</p>")
    pdf.set_toc([[1, "Limits", 1], [1, "Derivatives", 2], [1, "Integrals", 3]])
    pdf.save(d / "calc.pdf")

    prs = Presentation()
    for title, body in [("Chain Rule", "derivative of composite functions"), ("SQL Joins", "INNER JOIN")]:
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = title
        s.placeholders[1].text = body
    s.notes_slide.notes_text_frame.text = "remember outer joins"
    tbl = prs.slides[0].shapes.add_table(2, 2, Inches(1), Inches(5), Inches(4), Inches(1)).table
    tbl.cell(0, 0).text, tbl.cell(0, 1).text = "zone", "fare"
    prs.save(d / "slides.pptx")

    doc = docx.Document()
    doc.add_heading("Database design", level=1)
    doc.add_paragraph("BakuKart fare table schema.")
    t = doc.add_table(rows=1, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "card_id", "balance"
    doc.add_heading("Qeydlər", level=1)
    doc.add_paragraph("Azərbaycan dilində qeyd.")
    doc.save(d / "notes.docx")

    (d / "readme.md").write_text(
        "# Title\nintro line\n\nsecond para\n\n```\n# not a heading\n\ncode\n```\n## Sub\nlast\n")
    (d / "plain.txt").write_text("alpha\nbeta\n\ngamma\n")
    (d / "mod.py").write_text(
        "import os\n\n\n@decorator\ndef foo(x):\n    return x\n\n\nclass Bar:\n"
        "    def m(self):\n        pass\n\n\nif __name__ == '__main__':\n    foo(1)\n")
    (d / "prog.cpp").write_text(
        "#include <vector>\n\n// adds numbers\nint add(int a, int b) {\n  return a + b;\n}\n\n"
        "struct P {\n  int x;\n};\n")
    (d / "nb.ipynb").write_text(json.dumps({"cells": [
        {"cell_type": "markdown", "source": ["# Analysis\n", "text"]},
        {"cell_type": "code", "source": "import pandas as pd"},
        {"cell_type": "raw", "source": "ignored"},
    ]}))
    return d
