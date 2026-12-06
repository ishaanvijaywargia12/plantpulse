"""The one place that talks to the Claude API.

The agent loop (agent.py) needs only `create(system, tools, messages)` returning an object
with `.content`, `.stop_reason`, `.usage` and `.model`, so tests drive the loop with a
scripted fake and never touch the network.

Request settings, and why:
* Model claude-opus-5-5 by default (COPILOT_MODEL overrides it). Thinking is adaptive and
  always on for this model, so `thinking` is not sent; `effort` sets how hard it thinks.
* Prompt caching: the system prompt and tool list never change, and each turn of the loop
  re-sends the conversation so far, so automatic caching (`cache_control` at the top level)
  makes every turn after the first read most of its input from cache.
* Server-side refusal fallback (beta) is on: if the model declines, the API retries on a
  fallback model inside the same call instead of stopping. The model that answered is
  recorded per call.
* Credentials come from the environment (ANTHROPIC_API_KEY, or an `ant auth login`
  profile); nothing is hard-coded.
"""

from __future__ import annotations

import os

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# USD per million tokens, from Anthropic's model price table (as of 2026-11). Cache writes
# (5-minute TTL) cost 1.25x input; cache reads are listed separately. Used only to report
# the eval's cost; check current prices before relying on it.
PRICES = {"claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_read": 0.20,
                              "cache_write": 5.00}}


class AnthropicLLM:
    def __init__(self, model: str | None = None, effort: str = "medium",
                 max_tokens: int = 16000, fallbacks: bool = True) -> None:
        import anthropic  # imported here so offline code paths need no SDK

        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("COPILOT_MODEL", DEFAULT_MODEL)
        self.effort, self.max_tokens, self.fallbacks = effort, max_tokens, fallbacks

    def create(self, system: str, tools: list[dict], messages: list):
        kwargs = dict(model=self.model, max_tokens=self.max_tokens, system=system,
                      tools=tools, messages=messages,
                      output_config={"effort": self.effort},
                      cache_control={"type": "ephemeral"})
        if self.fallbacks:
            return self.client.beta.messages.create(
                betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
        return self.client.messages.create(**kwargs)


def cost_usd(model: str, usage: dict) -> float | None:
    p = PRICES.get(model)
    if p is None:
        return None
    return (usage["input_tokens"] * p["input"] + usage["output_tokens"] * p["output"]
            + usage["cache_read_input_tokens"] * p["cache_read"]
            + usage["cache_creation_input_tokens"] * p["cache_write"]) / 1e6
