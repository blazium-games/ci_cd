#!/usr/bin/env bash
# Fail the editor deploy unless every top-level Windows editor .exe is signed
# by Divine Games. Nested GodotSharp tools ship unsigned, matching prior releases.
set -euo pipefail

INPUT_DIR="${1:?extracted editor directory}"
SUFFIX="${2:?deploy channel suffix}"

command -v osslsigncode >/dev/null || { sudo apt-get update -qq && sudo apt-get install -y -qq osslsigncode; }

BAD=0
COUNT=0
for base in windows-editor-mono-64bit windows-editor-64bit windows-editor-mono-32bit windows-editor-32bit windows-editor-arm64 windows-editor-mono-arm64; do
  dir="${INPUT_DIR}/${base}-${SUFFIX}"
  [ -d "$dir" ] || { echo "::error::Missing Windows editor folder: $dir"; exit 1; }
  while IFS= read -r -d '' f; do
    COUNT=$((COUNT+1))
    SIG=$(mktemp)
    # osslsigncode refuses to write an existing path, and mktemp creates one.
    rm -f "$SIG"
    if ! osslsigncode extract-signature -in "$f" -out "$SIG" >/dev/null 2>&1 \
       || ! openssl pkcs7 -inform DER -in "$SIG" -print_certs 2>/dev/null | grep -q "Divine Games"; then
      echo "::error::Not signed by Divine Games: ${f#$INPUT_DIR/}"
      BAD=$((BAD+1))
    fi
    rm -f "$SIG"
  done < <(find "$dir" -maxdepth 1 -type f -iname '*.exe' -print0)
done

if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  echo "Checked ${COUNT} Windows executables, ${BAD} unsigned." >> "$GITHUB_STEP_SUMMARY"
fi
echo "Checked ${COUNT} Windows executables, ${BAD} unsigned."
[ "$COUNT" -gt 0 ] || { echo "::error::No Windows executables found to verify"; exit 1; }
[ "$BAD" -eq 0 ]
