"""Suppress common unsupported file/line citations in model text only."""

import re
from collections.abc import AsyncIterator, Iterator

from langchain_core.runnables import RunnableGenerator

# The model gets excerpts with gaps and no reliable line offsets. Do not publish
# model-authored file positions. Direct AST answers bypass this transformation.
_LOCATION = re.compile(
    r"(?P<ext>\.(?:py|md)`?)"
    r"(?:[ \t]{0,3}[（(](?:lines?[ \t]{0,2}|第[ \t]{0,2})\d{1,9}(?:[-–]\d{1,9})?[ \t]{0,2}行?[）)]"
    r"|[ \t]{1,3}(?:at |on )?lines? [0-9]{1,9}(?:[-–]\d{1,9})?(?!\d)"
    r"|[ \t]{0,3}第[ \t]{0,2}\d{1,9}(?:[-–]\d{1,9})?[ \t]{0,2}行"
    r"|(?:#L|:)\d{1,9}(?:-L?\d{1,9})?(?!\d))",
    re.IGNORECASE,
)
# Only delay a possible file suffix, not all generated text. Each supported
# location expression is shorter than the lookahead below.
_UNFINISHED = re.compile(r"\.(?:(?:py|md)[^\n]{0,48}|[pm]?)\Z", re.IGNORECASE)


def clean_locations(text: str) -> str:
    return _LOCATION.sub(r"\g<ext>", text)


class CitationStream:
    def __init__(self):
        self.pending = ""

    def feed(self, text: str) -> str:
        data = self.pending + text
        match = _UNFINISHED.search(data)
        offset = match.start() if match else len(data)
        self.pending = data[offset:]
        return clean_locations(data[:offset])

    def finish(self) -> str:
        text, self.pending = self.pending, ""
        return clean_locations(text)


def _filter(parts: Iterator[str]) -> Iterator[str]:
    state = CitationStream()
    for part in parts:
        if ready := state.feed(part):
            yield ready
    if tail := state.finish():
        yield tail


async def _afilter(parts: AsyncIterator[str]) -> AsyncIterator[str]:
    state = CitationStream()
    async for part in parts:
        if ready := state.feed(part):
            yield ready
    if tail := state.finish():
        yield tail


filter_locations = RunnableGenerator(_filter, atransform=_afilter)
