from brain import rag
from brain.search import Result

from .test_search import indexed  # noqa: F401  (fixture)


class EchoLLM:
    name = "echo"

    def __init__(self):
        self.calls = []

    def stream(self, system, prompt):
        self.calls.append((system, prompt))
        yield "ok"


def test_language_detection():
    assert rag.language("Zəncir qaydası nədir?") == "az"
    assert rag.language("zencir qaydasi nedir ve nece isleyir") == "az"  # ASCII-typed Azerbaijani
    assert rag.language("Where did we prove the chain rule?") == "en"
    assert "Answer in Azerbaijani." in rag.system_prompt("az")


def test_prompt_contains_tagged_excerpts():
    r = Result(1, "/x/Calculus Thomas.pdf", "pdf", "page", 160, 161, "3.6 The Chain Rule",
               "chain rule text " * 200, 0.1)
    p = rag.build_prompt("chain rule?", [r])
    assert "[Calculus Thomas.pdf, pp. 160–161]" in p and "3.6 The Chain Rule" in p
    assert len(p) < rag.EXCERPT + 300  # long chunks trimmed to an excerpt


def test_ask_uses_retrieved_sources(indexed):  # noqa: F811
    conn, emb, _ = indexed
    llm = EchoLLM()
    sources, stream = rag.ask(conn, emb, llm, "BakuKart fare table")
    assert "".join(stream) == "ok"
    assert sources and "[notes" in llm.calls[0][1]


def test_ask_without_sources_skips_llm(indexed):  # noqa: F811
    conn, _, _ = indexed
    llm = EchoLLM()
    sources, stream = rag.ask(conn, None, llm, "qqqzzzxxx")
    assert sources == [] and "".join(stream) == rag.NOT_FOUND["en"] and not llm.calls
