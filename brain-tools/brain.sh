#!/usr/bin/env bash
# brain.sh — agent-agnostic access to a LightRAG knowledge graph.
#
# The graph is now CLOSED behind an API key. Every request sends the
# `X-API-Key` header. The key is read from (in order):
#   1. env  LIGHTRAG_API_KEY
#   2. file at env LIGHTRAG_API_KEY_FILE (one line, the key)
#   3. file at  ~/.config/lightrag/api-key  (default fallback)
# If no key is found the script still runs (some deployments leave auth
# disabled on localhost) but warns on stderr — pass it anyway if present.
#
# Usage:
#   brain.sh query  "question" [local|global|hybrid|mix|naive] [--context]
#   brain.sh insert "one coherent record"
#
# query defaults to the cheap path (only_need_context=true) unless you
# explicitly ask for a generated answer with --answer. Cheap path returns
# raw graph context WITHOUT spending LLM tokens.
#
# JSON is built with python3 (safe with Cyrillic, quotes, newlines) — never
# string-interpolated into curl. Do NOT "optimize" back to echo/sed.
set -euo pipefail

LIGHTRAG_URL="${LIGHTRAG_URL:-http://localhost:9621}"

_resolve_key() {
  if [ -n "${LIGHTRAG_API_KEY:-}" ]; then
    printf '%s' "$LIGHTRAG_API_KEY"
    return 0
  fi
  local f="${LIGHTRAG_API_KEY_FILE:-$HOME/.config/lightrag/api-key}"
  if [ -f "$f" ]; then
    # first non-empty line, trimmed
    sed -n 's/[[:space:]]*$//;/./{p;q}' "$f"
    return 0
  fi
  return 1
}

_curl_auth() {
  # Emits the -H X-API-Key flag args (or nothing) on stdout, NUL-safe via array
  local key
  if key="$(_resolve_key)" && [ -n "$key" ]; then
    printf '%s' "$key"
  else
    return 1
  fi
}

CMD="${1:-}"

case "$CMD" in
  query)
    Q="${2:-}"
    MODE="hybrid"
    CTX="true"   # cheap by default (only_need_context)
    # parse optional positional mode + flags
    shift 2 2>/dev/null || true
    for arg in "$@"; do
      case "$arg" in
        local|global|hybrid|mix|naive|bypass) MODE="$arg" ;;
        --context) CTX="true" ;;
        --answer)  CTX="false" ;;
      esac
    done
    if [ -z "$Q" ] || [ "${#Q}" -lt 3 ]; then
      echo "Query must be at least 3 characters." >&2
      exit 1
    fi
    PAYLOAD=$(python3 -c 'import json,sys; print(json.dumps({"query":sys.argv[1],"mode":sys.argv[2],"only_need_context":(sys.argv[3]=="true")}, ensure_ascii=False))' "$Q" "$MODE" "$CTX")
    HDRS=(-H "Content-Type: application/json")
    if KEY="$(_curl_auth)"; then HDRS+=(-H "X-API-Key: $KEY"); else echo "brain.sh: no LightRAG API key found — sending unauthenticated." >&2; fi
    RESP=$(curl -s -m 45 -X POST "$LIGHTRAG_URL/query" "${HDRS[@]}" -d "$PAYLOAD") || { echo "Graph unreachable."; exit 0; }
    echo "$RESP" | python3 -c 'import sys,json
try:
    d=json.load(sys.stdin); print(d.get("response") or "No relevant context.")
except Exception:
    print("Graph returned an unexpected response.")'
    ;;
  insert)
    TEXT="${2:-}"
    SOURCE="${3:-tg-agent}"
    if [ -z "$TEXT" ]; then echo "Empty text." >&2; exit 1; fi
    PAYLOAD=$(python3 -c 'import json,sys; print(json.dumps({"text":sys.argv[1],"file_source":sys.argv[2]}, ensure_ascii=False))' "$TEXT" "$SOURCE")
    HDRS=(-H "Content-Type: application/json")
    if KEY="$(_curl_auth)"; then HDRS+=(-H "X-API-Key: $KEY"); else echo "brain.sh: no LightRAG API key found — sending unauthenticated." >&2; fi
    curl -s -m 60 -X POST "$LIGHTRAG_URL/documents/text" "${HDRS[@]}" -d "$PAYLOAD" >/dev/null \
      && echo "Written to graph." || echo "Failed to write to graph."
    ;;
  -h|--help|"")
    cat <<USAGE
brain.sh — LightRAG knowledge-graph CLI (agent-agnostic)

  brain.sh query  "question" [local|global|hybrid|mix|naive] [--context|--answer]
  brain.sh insert "record"   [file_source]

Auth: X-API-Key from \$LIGHTRAG_API_KEY, \$LIGHTRAG_API_KEY_FILE, or
      ~/.config/lightrag/api-key. URL from \$LIGHTRAG_URL (default localhost:9621).
query is cheap by default (--context / only_need_context); --answer spends LLM.
USAGE
    ;;
  *)
    echo "Unknown command: $CMD (try --help)" >&2
    exit 1
    ;;
esac
