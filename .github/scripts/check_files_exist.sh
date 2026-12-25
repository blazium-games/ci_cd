#!/usr/bin/env bash
# Stop when a file that belongs to the release is missing or empty.
# Reads one path per line. Usage: check_files_exist.sh [folder] < list
set -euo pipefail
FOLDER="${1:+$1/}"
COUNT=0; MISSING=0
while IFS= read -r FILE; do
  [ -n "$FILE" ] || continue
  COUNT=$((COUNT + 1))
  if [ ! -s "${FOLDER}${FILE}" ]; then
    echo "::error::Missing from the release: $(basename "$FILE")"
    MISSING=$((MISSING + 1))
  fi
done
echo "Checked ${COUNT} release files, ${MISSING} missing."
[ "$MISSING" -eq 0 ]
