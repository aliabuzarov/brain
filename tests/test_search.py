import shutil

import pytest

from brain import config, db, indexer
from brain.search import Filters, rrf, search, snippet, tokens

from .test_indexer import FakeEmbedder, run


def test_rrf_merges_and_rewards_agreement():
    scores = rrf({"vec": [1, 2, 3], "fts": [3, 4], "tri": [5]})
    ranked = sorted(scores, key=scores.get, reverse=True)
    assert ranked[0] == 3  # appears in two lists
    assert scores[1] > scores[2]  # rank order within a list
    assert scores[4] > scores[5]  # trigram list weighted lower
    assert rrf({}) == {}


def test_rrf_exact_values():
    s = rrf({"a": [10, 20], "b": [20]}, weights={"a": 1.0, "b": 1.0}, k=60)
    assert s[10] == pytest.approx(1 / 61)
    assert s[20] == pytest.approx(1 / 62 + 1 / 61)


def test_tokens_fold_azerbaijani():
    assert tokens("Düşüncə və şəhər") == ["Düşünce", "ve", "şeher"]


def test_snippet_highlights_with_folding():
    text = "Giriş. " + "boş söz " * 60 + "Burada zəncir qaydasının isbatı verilir. " + "son " * 40
    snip, spans = snippet(text, "zencir qaydasi")
    assert "zəncir qaydasının" in snip
    words = [snip[s:e] for s, e in spans]
    assert words == ["zəncir", "qaydasının"]
    assert snip.startswith("…") and snip.endswith("…")


def test_snippet_without_match_uses_start():
    snip, spans = snippet("abc def", "xyz")
    assert snip == "abc def" and spans == []


@pytest.fixture
def indexed(tmp_path, docs):
    cfg = config.Config(folders=[docs], path=tmp_path / "c.toml")
    conn = db.connect(tmp_path / "brain.db")
    emb = FakeEmbedder()
    shutil.copy(docs / "notes.docx", docs / "notes (1).docx")  # duplicate copy
    run(cfg, conn, emb)
    return conn, emb, docs


def test_keyword_search_finds_exact_terms_and_dedupes(indexed):
    conn, emb, docs = indexed
    res = search(conn, emb, "BakuKart fare table", k=5)
    assert res[0].name in ("notes.docx", "notes (1).docx") and res[0].location == "¶ 2"
    assert sum(r.name.startswith("notes") for r in res) == 1  # duplicate copy collapsed


def test_ascii_query_matches_azerbaijani_text(indexed):
    conn, emb, _ = indexed
    res = search(conn, None, "zencir qaydasi")  # typed without Azerbaijani keyboard
    assert res and res[0].name == "calc.pdf" and res[0].location == "p. 2"


def test_suffix_forms_match_via_trigram(indexed):
    conn, emb, _ = indexed
    res = search(conn, None, "dilindəki")  # doc has "dilində"
    assert any(r.name.startswith("notes") for r in res)


def test_filters(indexed):
    conn, emb, docs = indexed
    assert {r.ftype for r in search(conn, emb, "chain rule", filters=Filters(types=["pptx"]))} == {"pptx"}
    assert search(conn, emb, "chain rule", filters=Filters(folder=docs / "nope")) == []
    assert search(conn, emb, "chain rule", filters=Filters(since=4e9)) == []
    assert search(conn, emb, "chain rule", filters=Filters(folder=docs))
