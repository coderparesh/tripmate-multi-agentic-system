"""Keep prompts within Groq's per-request token limit.

Groq rejects a request (HTTP 413) when prompt tokens plus about 3,100 tokens it
reserves for the answer exceed the tokens-per-minute limit. That limit is 8,000
on the free tier, which leaves about 4,800 tokens for the whole prompt.
"""

import os
import re
from typing import Any

# Tokens available for agent results; the rest of the prompt is instructions.
PROMPT_TOKEN_BUDGET = int(os.getenv("PROMPT_TOKEN_BUDGET", "4000"))

# Deliberately overestimates: tables, URLs, and emoji cost far more tokens per
# character than prose, so a plain character limit is not safe.
_TOKEN_PATTERN = re.compile(r"[A-Za-z]{1,6}|\d{1,3}|[^\sA-Za-z0-9]|\n")


def estimate_tokens(text: str) -> int:
    """Return an offline, conservative token estimate."""
    return sum(1 for _ in _TOKEN_PATTERN.finditer(text))


def clip_to_tokens(value: Any, limit: int) -> str:
    """Return text cut to at most ``limit`` estimated tokens, marking any cut."""
    text = str(value or "")
    for count, match in enumerate(_TOKEN_PATTERN.finditer(text)):
        if count >= limit:
            return text[: match.start()].rstrip() + "\n[truncated]"
    return text


def fit_sections(
    sections: dict[str, Any],
    priority: str | None = None,
    budget: int | None = None,
) -> dict[str, str]:
    """Clip sections so that together they fit the budget.

    ``priority`` is served first, with up to 85% of the budget. The others share
    the remainder, and short sections pass their unused share to longer ones.
    """
    remaining = PROMPT_TOKEN_BUDGET if budget is None else budget
    texts = {name: str(value or "") for name, value in sections.items()}
    fitted: dict[str, str] = {}

    if priority is not None:
        fitted[priority] = clip_to_tokens(texts.pop(priority), int(remaining * 0.85))
        remaining -= estimate_tokens(fitted[priority])

    by_size = sorted(texts, key=lambda name: estimate_tokens(texts[name]))
    for index, name in enumerate(by_size):
        share = max(remaining, 0) // (len(by_size) - index)
        fitted[name] = clip_to_tokens(texts[name], share)
        remaining -= estimate_tokens(fitted[name])

    return fitted
