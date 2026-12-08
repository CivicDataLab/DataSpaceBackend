#!/bin/bash
# PR check: a change to a search document must bump its search_version, so the
# next deploy refills that index (deploys refill only changed indexes, see
# api/management/commands/refill_search_indexes.py). A change to a shared file
# such as analysers.py touches every index, so every document needs a bump.
# A change that does not alter what is stored (comments, refactors) skips the
# check with the PR label "search-no-refill".
#
# Usage: bash scripts/check-search-versions.sh <base-ref>
set -euo pipefail

BASE="$1"
DIR=search/documents

changed=$(git diff --name-only "$BASE"...HEAD -- "$DIR" | grep '\.py$' || true)
if [ -z "$changed" ]; then
  echo "No search document changes."
  exit 0
fi

documents=$(git grep -l "search_version = " HEAD -- "$DIR" | sed 's/^HEAD://' | sort)
shared=$(grep -v -e '_document\.py$' -e '/__init__\.py$' <<<"$changed" || true)
if [ -n "$shared" ]; then
  need="$documents"
else
  need=$(comm -12 <(sort <<<"$changed") <(echo "$documents"))
fi

missing=""
for file in $need; do
  if ! git diff "$BASE"...HEAD -- "$file" | grep -qE '^\+\s*search_version = '; then
    missing="$missing $file"
  fi
done

if [ -n "$missing" ]; then
  echo "::error::Search documents changed without a search_version bump:$missing"
  echo "Bump search_version in each listed file so the next deploy refills its index."
  echo "If the change does not alter what is stored in search, add the label search-no-refill."
  exit 1
fi
echo "Search versions bumped for every changed index."
