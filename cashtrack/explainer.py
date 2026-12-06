"""Optional language-model step for the advisor (NFR-07, CP5).

The advisor's rules find each problem. This step asks Claude to explain a finding in plain words
and say what a manager should check next. It is only a second way of saying the same thing:

* Claude sees only the finding's text (table numbers and dollar amounts). No staff names, guest
  details or records are sent.
* Claude's text never changes a record and never replaces the finding. Both are shown, and a
  person still accepts or rejects the suggestion (CP5).
* An explanation is thrown away if it mentions a number that is not in the finding, so the model
  cannot invent an amount. The rule's own message is shown instead.
* Anything that goes wrong (the package is missing, no sign-in, no network, a refusal) also falls
  back to the rule's own message, so the prototype works the same without it.

It is off unless CASHTRACK_AI=claude is set.
"""
from __future__ import annotations

import os
import re
from typing import Protocol

MODEL = "claude-opus-5-5"
MAX_CHARS = 600

SYSTEM_PROMPT = (
    "You help the manager of a small restaurant understand findings from a cash-tracking system. "
    "You will get one finding that the system's rules produced. Explain it in two or three short, "
    "plain sentences for someone with no accounting background: what it probably means and what to "
    "check next. Use only the numbers that appear in the finding; do not calculate or invent new "
    "ones. Do not guess who caused a problem or blame anyone. Do not say that any record was changed; "
    "only a manager can approve a change. Reply with the explanation only."
)

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


class Explainer(Protocol):
    name: str

    def explain(self, kind: str, message: str, confidence: float) -> str | None:
        """Return a plain-language explanation, or None to keep the rule's own message."""


def numbers_in(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def is_safe(explanation: str, finding: str) -> bool:
    """Reject empty or long text and any number the finding does not contain."""
    text = explanation.strip()
    return bool(text) and len(text) <= MAX_CHARS and numbers_in(text) <= numbers_in(finding)


class ClaudeExplainer:
    """Calls Claude through the official anthropic package. `client` can be swapped in tests."""
    name = MODEL

    def __init__(self, client=None):
        if client is None:
            import anthropic  # optional dependency: pip install "cashtrack[ai]"
            client = anthropic.Anthropic()  # API key or `ant auth login` profile from the environment
        self.client = client

    def explain(self, kind: str, message: str, confidence: float) -> str | None:
        try:
            response = self.client.beta.messages.create(
                model=MODEL,
                max_tokens=1024,
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content":
                           f"Finding type: {kind.replace('_', ' ')}\n"
                           f"Rule confidence: {confidence:.0%}\n"
                           f"Finding: {message}"}],
            )
        except Exception:  # network, auth, rate limit: keep the rule's message
            return None
        if response.stop_reason == "refusal":
            return None
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        return text if is_safe(text, message) else None


def default_explainer() -> Explainer | None:
    """Claude when CASHTRACK_AI=claude and the anthropic package is installed; otherwise none."""
    if os.environ.get("CASHTRACK_AI", "").lower() != "claude":
        return None
    try:
        return ClaudeExplainer()
    except Exception:
        return None
