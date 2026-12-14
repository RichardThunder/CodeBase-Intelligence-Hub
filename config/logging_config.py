"""Log operational metadata only. Prompts and provider configuration may contain code."""

import logging
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

logger = logging.getLogger(__name__)


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )


class LLMRequestLogger(BaseCallbackHandler):
    def on_llm_start(
        self, serialized: dict | None, prompts: list[str], **kwargs: Any
    ) -> None:
        logger.info("llm_start prompts=%d", len(prompts))

    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        logger.info("llm_end generations=%d", len(response.generations))

    def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        logger.error("llm_error type=%s", type(error).__name__)
