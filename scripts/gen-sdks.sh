#!/usr/bin/env bash
# Generate Folio PDF API clients with openapi-generator.
#
#   scripts/gen-sdks.sh [server-url] [languages...]
#
#   scripts/gen-sdks.sh                                   # http://127.0.0.1:8000, all languages
#   scripts/gen-sdks.sh https://folio.example.com python typescript
#   FOLIO_API_KEY=folio_... scripts/gen-sdks.sh https://folio.example.com
#
# Downloads <server>/openapi.json to sdk/generated/openapi.json, then runs openapi-generator-cli
# with the configs in sdk/openapi-generator/<lang>.yaml (typescript, python, java, csharp). It uses
# `npx @openapitools/openapi-generator-cli` when Node is available (that needs Java), otherwise the
# openapitools/openapi-generator-cli Docker image. Output lands in sdk/generated/<lang>/.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER="${1:-${FOLIO_URL:-http://127.0.0.1:8000}}"
shift || true
LANGS=("$@")
if [ ${#LANGS[@]} -eq 0 ]; then LANGS=(typescript python java csharp); fi
GEN_VERSION="${OPENAPI_GENERATOR_VERSION:-7.10.0}"

case "$SERVER" in
  http://*|https://*) ;;
  *) echo "error: server URL must start with http:// or https:// (got: $SERVER)" >&2; exit 2 ;;
esac

OUT="$ROOT/sdk/generated"
mkdir -p "$OUT"
SPEC="$OUT/openapi.json"

echo "Downloading ${SERVER%/}/openapi.json"
AUTH=()
if [ -n "${FOLIO_API_KEY:-}" ]; then AUTH=(-H "Authorization: Bearer $FOLIO_API_KEY"); fi
curl --fail --silent --show-error --location --max-time 60 "${AUTH[@]}" -o "$SPEC.tmp" "${SERVER%/}/openapi.json"
mv "$SPEC.tmp" "$SPEC"

run_generator() {
  local lang="$1" cfg="sdk/openapi-generator/$1.yaml"
  if [ ! -f "$ROOT/$cfg" ]; then
    echo "error: unknown language '$lang' (no $cfg)" >&2
    return 2
  fi
  echo "Generating $lang client"
  if command -v npx >/dev/null 2>&1 && command -v java >/dev/null 2>&1; then
    (cd "$ROOT" && OPENAPI_GENERATOR_VERSION="$GEN_VERSION" npx --yes @openapitools/openapi-generator-cli@2.15.3 \
      generate -i sdk/generated/openapi.json -c "$cfg" --skip-validate-spec)
  elif command -v docker >/dev/null 2>&1; then
    docker run --rm -u "$(id -u):$(id -g)" -v "$ROOT:/local" -w /local \
      "openapitools/openapi-generator-cli:v$GEN_VERSION" \
      generate -i sdk/generated/openapi.json -c "$cfg" --skip-validate-spec
  else
    echo "error: need Node.js + Java (for npx openapi-generator-cli) or Docker" >&2
    return 1
  fi
}

for lang in "${LANGS[@]}"; do
  run_generator "$lang"
done

echo "Done. Clients are in sdk/generated/: ${LANGS[*]}"
