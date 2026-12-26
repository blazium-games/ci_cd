#!/usr/bin/env bash
# Reads the answer of `chauffeur info --json` and prints only the state and the ids of the project.
# The logs are public. The whole answer has signed links to the pictures of a page that can still be a draft.
set -euo pipefail

if ! jq -e '{ok} + ((.game.info // .game // .) | {game_uid, status, visibility, builds})' 2>/dev/null; then
  echo "::error::blazium.games gave an answer that could not be read." >&2
  exit 1
fi
