#!/usr/bin/env bash
# Score the copilot (or the lookup-table baseline) on the labelled scenarios.
#
#   scripts/copilot_eval.sh baseline            # no LLM, free, ~15 s
#   scripts/copilot_eval.sh ollama [--only ID…] # local open model on CPU: free, slow
#   scripts/copilot_eval.sh claude [--only ID…] # calls the Claude API: costs money
#
# The API key comes from ANTHROPIC_API_KEY in your shell or in the git-ignored .env; it is
# passed to the container at run time and never written into an image or a result file.
set -euo pipefail
cd "$(dirname "$0")/.."
AGENT=${1:?usage: copilot_eval.sh baseline|claude [eval args]}
shift
OUT=${OUT:-results/m5-$AGENT}
scripts/init_env.sh >/dev/null
docker compose --profile tools build -q copilot
if [ "$AGENT" = claude ] && [ -z "${ANTHROPIC_API_KEY:-}" ] && ! grep -q '^ANTHROPIC_API_KEY=.' .env; then
  echo "ANTHROPIC_API_KEY is not set (shell or .env). Create a key at" >&2
  echo "https://platform.claude.com/settings/keys and export it, then re-run." >&2
  exit 2
fi
if [ "$AGENT" = ollama ]; then
  # The native Ollama app (https://ollama.com/download) on the host: it uses the GPU.
  # Pull the model through its HTTP API (a no-op once downloaded).
  MODEL=${OLLAMA_MODEL:-qwen3:8b}
  if ! curl -sf localhost:11434/api/version >/dev/null; then
    echo "Ollama is not running on localhost:11434. Install it from https://ollama.com/download" >&2
    echo "and open it, then re-run." >&2
    exit 2
  fi
  curl -sf localhost:11434/api/pull -d "{\"model\": \"$MODEL\", \"stream\": false}" >/dev/null
fi
mkdir -p "$OUT"
docker compose --profile tools run --rm --no-deps --user "$(id -u)" -v "$PWD/$OUT:/out" \
  copilot eval --agent "$AGENT" --out /out "$@"
echo "results in $OUT"
