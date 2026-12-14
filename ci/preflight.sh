#!/usr/bin/env bash
# Test the committed tree, excluding untracked files, local configuration and credentials.
set -euo pipefail
umask 022
cd "$(dirname "$0")/.."
commit=$(git rev-parse --verify "${1:-HEAD}^{commit}")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
git archive "$commit" | tar -x -C "$work"
echo "Checking $commit"
(
    cd "$work"
    bash ci/compose.sh
    bash ci/ubuntu.sh
)
printf "%s\n" "$commit" > "$(git rev-parse --git-path oneqgis-preflight)"
echo "Passed both container suites for $commit"
