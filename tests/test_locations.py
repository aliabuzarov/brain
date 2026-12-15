"""R3: every chunk has one exact location, used for display, citations and opening."""

import hashlib
import json

import pymupdf
import pytest
from pptx import Presentation
from typer.testing import CliRunner

from brain import chunker, cli, config, db, indexer, opener, rag, search
from brain.extract import extract

from .test_indexer import FakeEmbedder, env, run  # noqa: F401  (pytest fixture + helper)


def make_pdf(path, pages, labels=None):
    doc = pymupdf.open()
    for body in pages:
        doc.new_page().insert_htmlbox((72, 72, 520, 770), f"<p>{body}</p>")
    if labels:
        doc.set_page_labels(labels)
    doc.save(path)
    return path


def index(tmp_path, folder, emb=None):
    cfg = config.Config(folders=[folder], path=tmp_path / "c.toml")
    conn = db.connect(tmp_path / "brain.db")
    emb = emb or FakeEmbedder()
    stats = indexer.Stats()
    indexer.store(conn, emb, indexer.plan(conn, cfg, stats), stats)
    return conn, stats


def chunks_of(conn, name):
    return conn.execute("SELECT c.* FROM chunks c JOIN files f ON f.id = c.file_id WHERE f.path LIKE ? "
                        "ORDER BY c.ord", (f"%/{name}",)).fetchall()


class TopicEmbedder(FakeEmbedder):
    """Deterministic semantics: anything about photosynthesis maps to one direction."""

    def embed(self, texts):
        self.calls += len(texts)
        out = []
        for t in texts:
            if "photosynthesis" in t.lower() or "light into chemical energy" in t:
                out.append([1.0] + [0.0] * 7)
            else:
                out.append([0.0] + [b / 255 + 0.01 for b in hashlib.sha256(t.encode()).digest()[:7]])
        return out


def test_pdf_chunks_never_span_pages(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    long = " ".join(f"Sentence {i} of the long page about limits." for i in range(120))
    make_pdf(folder / "book.pdf", ["Short page one about sets.", long, "Short page three about groups."])
    conn, _ = index(tmp_path, folder)
    rows = chunks_of(conn, "book.pdf")
    assert all(r["start"] == r["end"] for r in rows)
    pages = [r["start"] for r in rows]
    assert pages[0] == 1 and pages[-1] == 3 and pages.count(2) > 1  # long page split, still page 2
    assert not any("sets" in r["text"] for r in rows if r["start"] == 2)  # no overlap across pages


def test_pdf_hit_on_page_n_opens_page_n(tmp_path, monkeypatch):
    folder = tmp_path / "docs"
    folder.mkdir()
    pdf = make_pdf(folder / "bio.pdf", ["Cells have membranes.", "Plants convert light into chemical energy.",
                                        "Animals eat plants."])
    emb = TopicEmbedder()
    conn, _ = index(tmp_path, folder, emb)
    (hit,) = search.search(conn, emb, "photosynthesis", k=1)  # no lexical match: vector only
    assert hit.location == "p. 2" and hit.target == 2
    search.save_last([hit])
    launched = []
    monkeypatch.setattr(opener, "pdf_viewer", lambda: ("org.gnome.Evince", True))
    monkeypatch.setattr(opener, "_detach", launched.append)
    monkeypatch.setattr(cli, "_cfg", lambda: config.Config(folders=[folder]))
    assert CliRunner().invoke(cli.app, ["open", "1"]).exit_code == 0
    assert launched == [["evince", "-i", "2", str(pdf)]]


def test_pdf_page_label_stored_and_displayed(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    labels = [{"startpage": 0, "prefix": "", "style": "r", "firstpagenum": 1},
              {"startpage": 2, "prefix": "", "style": "D", "firstpagenum": 1}]
    make_pdf(folder / "thesis.pdf", ["Preface acknowledgements.", "Contents overview.",
                                     "Chapter one introduction.", "Chapter one continued."], labels)
    conn, _ = index(tmp_path, folder)
    assert [(r["start"], r["label"]) for r in chunks_of(conn, "thesis.pdf")] == \
        [(1, "i"), (2, "ii"), (3, "1"), (4, "2")]
    (hit,) = search.search(conn, None, "introduction", k=1)
    assert hit.location == "p. 1 (PDF 3)" and hit.target == 3
    (hit,) = search.search(conn, None, "acknowledgements", k=1)
    assert hit.location == "p. i (PDF 1)"


def test_location_formatter():
    from brain.extract import format_location as fmt

    assert fmt("page", 160, 160, "142") == "p. 142 (PDF 160)"
    assert fmt("page", 160, 160) == fmt("page", 160, 160, "160") == "p. 160"
    assert fmt("slide", 7, 7) == "slide 7"
    assert fmt("line", 10, 40) == "lines 10–40" and fmt("line", 3, 3) == "line 3"
    assert fmt("cell", 4, 4, sub_start=2, sub_end=5) == "cell 4, lines 2–5"


def test_opener_uses_physical_index_for_evince(monkeypatch):
    launched = []
    monkeypatch.setattr(opener, "default_app", lambda mime: "org.gnome.Evince")
    monkeypatch.setattr(opener.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(opener, "_detach", launched.append)
    opener.open_at("/x/book.pdf", "pdf", "page", 160)
    assert launched == [["evince", "-i", "160", "/x/book.pdf"]]  # -p would be the printed label


def test_pptx_chunks_never_span_slides(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    prs = Presentation()
    for title, body in [("Sets", "union intersection"), ("Joins", "inner outer"), ("Graphs", "nodes edges")]:
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text, s.placeholders[1].text = title, body
    prs.slides[1].notes_slide.notes_text_frame.text = "remember the left join"
    prs.save(folder / "deck.pptx")
    conn, _ = index(tmp_path, folder)
    rows = chunks_of(conn, "deck.pptx")
    assert [(r["start"], r["end"]) for r in rows] == [(1, 1), (2, 2), (3, 3)]
    assert "left join" in rows[1]["text"] and "left join" not in rows[0]["text"] + rows[2]["text"]


def _assert_marks_match_source(rows, lines):
    """Each mark's text is exactly the source line it names; start/end are the chunk's own lines."""
    for r in rows:
        marks = json.loads(r["marks"])
        assert marks[0][1] == r["start"] and marks[-1][1] == r["end"]
        for off, ln in marks:
            text = r["text"][off:].split("\n", 1)[0]
            assert lines[ln - 1].startswith(text) and text, (ln, text)


def test_code_chunk_line_ranges_exact(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    src = "def area(r):\n    pi = 3.14159\n    return pi * r * zylophone_radius\n"
    (folder / "geo.py").write_text(src)
    conn, _ = index(tmp_path, folder)
    (hit,) = search.search(conn, None, "zylophone_radius", k=1)
    assert hit.location == "lines 1–3" and hit.target == 3

    body = "\n".join(f"    v{i} = step({i})  # padding to make the lines longer than usual" for i in range(150))
    (folder / "big.py").write_text("import os\n\n\ndef big():\n" + body + "\n\n\nclass K:\n    pass\n")
    conn, _ = index(tmp_path, folder)
    rows = chunks_of(conn, "big.py")
    assert len(rows) > 2
    _assert_marks_match_source(rows, (folder / "big.py").read_text().splitlines())


def test_markdown_line_ranges_exact(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    paras = [f"# Section {s}\n" + "\n".join(f"Line marker{s}q{i} " + "word " * 12 for i in range(8))
             for s in range(6)]
    text = "\n\n\n".join(paras) + "\n\n" + "x" * 900 + " tail\n"  # blank-line runs + a very long line
    (folder / "notes.md").write_text(text)
    conn, _ = index(tmp_path, folder)
    rows = chunks_of(conn, "notes.md")
    assert len(rows) > 2
    _assert_marks_match_source(rows, text.splitlines())
    (hit,) = search.search(conn, None, "marker3q5", k=1)
    assert text.splitlines()[hit.target - 1].startswith("Line marker3q5")


def test_notebook_chunks_are_cells_with_lines(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "nb.ipynb").write_text(json.dumps({"cells": [
        {"cell_type": "markdown", "source": ["# Analysis\n", "intro"]},
        {"cell_type": "code", "source": "import pandas as pd\n\ndf = pd.read_csv('quokka.csv')\ndf.head()"},
    ]}))
    conn, _ = index(tmp_path, folder)
    rows = chunks_of(conn, "nb.ipynb")
    assert [(r["start"], r["sub_start"], r["sub_end"]) for r in rows] == [(1, 1, 2), (2, 1, 4)]
    (hit,) = search.search(conn, None, "quokka", k=1)
    assert hit.location == "cell 2, lines 1–4"


def test_ask_citation_uses_resolved_location(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    make_pdf(folder / "thesis.pdf", ["Preface.", "Contents.", "Chapter one introduction."],
             [{"startpage": 0, "style": "r", "firstpagenum": 1}, {"startpage": 2, "style": "D", "firstpagenum": 1}])
    conn, _ = index(tmp_path, folder)
    (hit,) = search.search(conn, None, "introduction", k=1)
    assert rag.tag(hit) == "[thesis.pdf, p. 1 (PDF 3)]"
    assert "[thesis.pdf, p. 1 (PDF 3)]" in rag.build_prompt("introduction?", [hit])


def test_chunker_version_bump_reextracts_incrementally(env):  # noqa: F811
    cfg, conn, emb, docs = env
    run(cfg, conn, emb)
    ids = dict(conn.execute("SELECT path, id FROM files").fetchall())
    n_chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    conn.execute("UPDATE files SET chunker_version = NULL")  # as indexed by the previous chunker
    conn.commit()
    calls = emb.calls
    s = run(cfg, conn, emb)
    assert s.updated == len(ids) and s.added == s.deleted == 0
    assert dict(conn.execute("SELECT path, id FROM files").fetchall()) == ids  # updated in place, no reset
    assert 0 <= emb.calls - calls < n_chunks and s.chunks_reused > 0  # unchanged chunk text reuses vectors
    assert {r[0] for r in conn.execute("SELECT chunker_version FROM files")} == {chunker.CHUNKER_VERSION}
    assert db.get_meta(conn, "chunker_version") == str(chunker.CHUNKER_VERSION)
    calls = emb.calls
    s = run(cfg, conn, emb)
    assert s.unchanged == len(ids) and emb.calls == calls


def test_extract_keeps_page_labels(tmp_path):
    pdf = make_pdf(tmp_path / "l.pdf", ["one", "two"], [{"startpage": 0, "style": "r", "firstpagenum": 1}])
    assert [(s.start, s.label) for s in extract(pdf)] == [(1, "i"), (2, "ii")]
