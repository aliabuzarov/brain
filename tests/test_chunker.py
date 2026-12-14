from brain.chunker import OVERLAP, TARGET, chunk, clean_prose
from brain.extract import Segment


def test_pages_pack_and_span_locations():
    pages = [Segment(f"Sentence number {i} about limits. " * 20, "page", i, i, "Limits") for i in range(1, 6)]
    chunks = chunk(pages)
    assert len(chunks) > 1
    assert all(len(c.text) <= TARGET + 400 for c in chunks)
    assert chunks[0].start == 1 and chunks[-1].end == 5
    assert all(c.start <= c.end for c in chunks)


def test_overlap_between_consecutive_chunks():
    seg = Segment(" ".join(f"Fact {i} is true." for i in range(400)), "page", 1, 1)
    a, b = chunk([seg])[:2]
    shared = b.text[: OVERLAP // 2]
    assert shared in a.text  # next chunk starts with the tail of the previous one


def test_heading_change_starts_new_chunk_without_overlap():
    segs = [Segment("alpha " * 300, "page", 1, 1, "Chapter 1"), Segment("beta " * 300, "page", 2, 2, "Chapter 2")]
    chunks = chunk(segs)
    ch2 = [c for c in chunks if c.heading == "Chapter 2"]
    assert ch2 and "alpha" not in ch2[0].text


def test_small_sections_merge():
    segs = [Segment(f"def f{i}(): pass", "line", i, i, f"def f{i}") for i in range(1, 6)]
    (c,) = chunk(segs)
    assert (c.start, c.end, c.heading) == (1, 5, "def f1")


def test_code_line_numbers_exact_when_split():
    lines = [f"    x_{i} = compute({i})  # some padding to make lines longer" for i in range(200)]
    chunks = chunk([Segment("\n".join(lines), "line", 11, 210, "def big")])
    assert len(chunks) > 1
    for c in chunks:  # each chunk's text must be exactly the source lines it claims
        assert c.text.split("\n") == lines[c.start - 11 : c.end - 11 + 1]
    assert chunks[0].start == 11 and chunks[-1].end == 210


def test_unicode_normalization_and_spaces():
    nfd = "Düşüncë test\t\tok"
    assert clean_prose(nfd) == "Düşüncë test ok"
    (c,) = chunk([Segment("ə" + "̇", "line", 1, 1)])
    assert c.hash == chunk([Segment("ə̇", "line", 1, 1)])[0].hash
