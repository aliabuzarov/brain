"""`brain ask`: retrieve with hybrid search, answer only from those excerpts, with citations."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterator

from .extract import format_location
from .models.embedder import Embedder
from .models.llm import LLM
from .search import Result, SearchBackendError, search, snippet

K = 5
EXCERPT = 1200  # chars per source; prompt processing dominates latency on CPU

SYSTEM = """You are a careful assistant answering questions from the user's own notes.
Rules:
- Use ONLY the numbered excerpts provided. Do not use outside knowledge.
- After every claim, cite its source tag exactly as written, e.g. [Calculus Thomas.pdf, p. 142].
- If the excerpts do not contain the answer, reply only that it is not in the notes
  (in Azerbaijani: "Bu barədə qeydlərinizdə məlumat tapmadım."). Never guess.
- Be concise. {language}"""

_AZ_CHARS = re.compile(r"[əğışçöüƏĞİŞÇÖÜ]")
_AZ_WORDS = {"nədir", "nedir", "necə", "nece", "harada", "niyə", "niye", "hansı", "hansi", "nə", "ne",
             "üçün", "ucun", "və", "ve", "nəyə", "neye", "kim", "haqqında", "haqqinda", "izah", "et"}

NOT_FOUND = {"az": "Bu barədə qeydlərinizdə məlumat tapmadım.",
             "en": "I couldn't find anything about this in your notes."}


def language(question: str) -> str:
    words = set(re.findall(r"\w+", question.lower()))
    if _AZ_CHARS.search(question) or len(words & _AZ_WORDS) >= 2:
        return "az"
    return "en"


def tag(r: Result) -> str:
    return f"[{r.name}, {format_location(r.kind, r.start, r.end)}]"


def build_prompt(question: str, results: list[Result]) -> str:
    blocks = []
    for i, r in enumerate(results, start=1):
        text = r.text if len(r.text) <= EXCERPT else snippet(r.text, question, EXCERPT)[0]
        blocks.append(f"Excerpt {i} {tag(r)}" + (f" — {r.heading}" if r.heading else "") + f"\n{text}")
    return "Excerpts:\n\n" + "\n\n".join(blocks) + f"\n\nQuestion: {question}"


def system_prompt(lang: str) -> str:
    return SYSTEM.format(language="Answer in Azerbaijani." if lang == "az" else "Answer in English.")


def ask(conn: sqlite3.Connection, embedder: Embedder | None, llm: LLM, question: str,
        k: int = K, on_backend_warning: Callable[[SearchBackendError], None] | None = None,
        ) -> tuple[list[Result], Iterator[str]]:
    """Returns (sources, streamed answer). Raises SearchBackendError like search()."""
    results = search(conn, embedder, question, k=k, on_backend_warning=on_backend_warning)
    lang = language(question)
    if not results:
        return [], iter([NOT_FOUND[lang]])
    return results, llm.stream(system_prompt(lang), build_prompt(question, results))
