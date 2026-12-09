#!/usr/bin/env bash
# Fetches the course dataset into this project (macOS / Linux).
# Copies data/, changes/ and eval/questions_public.jsonl from the course repository.
# These paths are git-ignored: the data belongs to the programme and is not redistributed here.
set -euo pipefail

COURSE_REPO="https://github.com/fnusatvik07/p1-policypilot.git"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CACHE="$ROOT/.course"

if [ -d "$CACHE/.git" ]; then
  echo "Updating course repo in $CACHE"
  git -C "$CACHE" pull --ff-only
else
  echo "Cloning course repo into $CACHE"
  git clone --depth 1 "$COURSE_REPO" "$CACHE"
fi

for dir in data changes; do
  rm -rf "${ROOT:?}/$dir"
  cp -R "$CACHE/$dir" "$ROOT/$dir"
  echo "Copied $dir/"
done

mkdir -p "$ROOT/eval"
cp "$CACHE/eval/questions_public.jsonl" "$ROOT/eval/questions_public.jsonl"
echo "Copied eval/questions_public.jsonl"
echo "Done."
