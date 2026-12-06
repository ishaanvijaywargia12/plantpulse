"""A free, local LLM for the copilot: an open-weights model served by Ollama.

The agent loop speaks the Messages-API shape (content blocks: text, tool_use, tool_result).
This adapter translates that history into Ollama's chat format on every call, and
translates the reply back, so agent.py, the tools and the eval are the same code for Claude
and for a local model:

    ours                                      Ollama /api/chat
    system prompt                             {"role": "system", ...}
    assistant [text, tool_use...]             {"role": "assistant", content, tool_calls}
    user [tool_result...]                     one {"role": "tool", tool_name, content} each
    tool definitions (input_schema)           {"type": "function", "function": {parameters}}

Differences from the Claude path that matter for the results:
* No strict tool schemas: the model can produce malformed arguments. tools.validate_args
  turns them into error results the model can correct, and the eval counts them.
* Context is limited by memory: num_ctx tokens of history. If a conversation outgrows it,
  Ollama silently drops the oldest tokens, so the eval records prompt sizes.
* It runs on the CPU inside Docker (no GPU there on macOS): slow, but free and offline.

Plain HTTP with the standard library: one endpoint, no client package to vet.
"""

from __future__ import annotations

import json
import os
import urllib.request

DEFAULT_MODEL = "qwen3:8b"


class OllamaLLM:
    def __init__(self, model: str | None = None, url: str | None = None,
                 num_ctx: int = 16384, think: bool = True, timeout_s: float = 900) -> None:
        self.model = model or os.environ.get("OLLAMA_MODEL", DEFAULT_MODEL)
        self.url = (url or os.environ.get("OLLAMA_URL", "http://ollama:11434")) + "/api/chat"
        self.num_ctx, self.think, self.timeout_s = num_ctx, think, timeout_s
        self.max_prompt_tokens = 0   # largest prompt seen: did a conversation near num_ctx?
        self._ids = 0

    def create(self, system: str, tools: list[dict], messages: list) -> dict:
        body = {
            "model": self.model, "stream": False, "think": self.think,
            "messages": [{"role": "system", "content": system}, *to_ollama(messages)],
            "tools": [{"type": "function", "function": {
                "name": t["name"], "description": t["description"],
                "parameters": t["input_schema"]}} for t in tools],
            # Fixed seed: reruns give the same answers on the same machine.
            "options": {"num_ctx": self.num_ctx, "seed": 7},
        }
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
            out = json.load(r)
        self.max_prompt_tokens = max(self.max_prompt_tokens, out.get("prompt_eval_count", 0))
        return self._from_ollama(out)

    def _from_ollama(self, out: dict) -> dict:
        msg = out["message"]
        content = []
        if msg.get("content", "").strip():
            content.append({"type": "text", "text": msg["content"]})
        for call in msg.get("tool_calls") or []:
            fn = call["function"]
            args = fn.get("arguments", {})
            if isinstance(args, str):  # some models emit a JSON string
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"_unparseable": args}
            self._ids += 1
            content.append({"type": "tool_use", "id": f"call_{self._ids}",
                            "name": fn["name"], "input": args})
        if out.get("done_reason") == "length":
            stop = "max_tokens"
        else:
            stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        return {"content": content, "stop_reason": stop, "model": out.get("model", self.model),
                "usage": {"input_tokens": out.get("prompt_eval_count", 0),
                          "output_tokens": out.get("eval_count", 0),
                          "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}


def to_ollama(messages: list[dict]) -> list[dict]:
    """Our message history (dict blocks, as this adapter returns them) -> Ollama's."""
    out, names = [], {}
    for m in messages:
        c = m["content"]
        if isinstance(c, str):
            out.append({"role": m["role"], "content": c})
        elif m["role"] == "assistant":
            calls = [b for b in c if b["type"] == "tool_use"]
            names.update({b["id"]: b["name"] for b in calls})
            out.append({"role": "assistant",
                        "content": "".join(b["text"] for b in c if b["type"] == "text"),
                        "tool_calls": [{"function": {"name": b["name"], "arguments": b["input"]}}
                                       for b in calls]})
        else:  # user turn of tool results
            out += [{"role": "tool", "tool_name": names.get(b["tool_use_id"], ""),
                     "content": b["content"]} for b in c if b["type"] == "tool_result"]
    return out
