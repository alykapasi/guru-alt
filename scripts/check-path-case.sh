#!/usr/bin/env bash
# Fails when two tracked files would be one module on a case-insensitive filesystem (macOS,
# Windows). Extensions are dropped first, because imports leave them off: `lessonBlocks.ts` and
# `LessonBlocks.tsx` are both `./LessonBlocks` to a resolver that ignores case, so macOS loaded
# whichever it found first while Linux CI built the right one. The same name in the same case
# (`Button.tsx` beside `Button.css`) is not a clash, so exact duplicates are folded first.
set -euo pipefail
clashes=$(git ls-files | sed -E 's/\.(d\.ts|tsx?|jsx?|mjs|cjs|py|css)$//' | sort -u | sort -f | uniq -di)
if [ -n "$clashes" ]; then
  echo "These paths differ only by case or extension, so they clash on macOS and Windows:"
  echo "$clashes"
  exit 1
fi
