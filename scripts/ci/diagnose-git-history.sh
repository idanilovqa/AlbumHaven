#!/usr/bin/env bash
# Temporary: shows whether the checkout's history is cut, and where. Removed before merge.
# Usage: diagnose-git-history.sh <label>
set -u
echo "== git history after: $1"
git --version
echo "is-shallow: $(git rev-parse --is-shallow-repository)"
if [ -f .git/shallow ]; then echo ".git/shallow ($(wc -l < .git/shallow) lines):"; head -20 .git/shallow; fi
[ -f .git/info/grafts ] && { echo ".git/info/grafts:"; head -20 .git/info/grafts; }
[ -f .git/objects/info/alternates ] && { echo "alternates:"; cat .git/objects/info/alternates; }
echo "replace refs: $(git replace -l | wc -l)"
git config --local --list | grep -viE 'extraheader|^remote\.origin\.url' || true
ls -la .git | head -40
# This pull request's pair, then #324's stale pair (base e48ea94 is not an ancestor of head 9a4dceee).
for pair in "${PR_BASE_SHA:-} ${PR_HEAD_SHA:-}" "e48ea94dce92aae3f2f381d4d969c241fbcb1f22 9a4dceee059b1351635d30d919c6904e426998a2"; do
  set -- $pair
  [ $# -eq 2 ] || continue
  mb=$(git merge-base "$1" "$2"); rc=$?
  echo "merge-base ${1:0:9} ${2:0:9} -> rc=$rc ${mb:0:9}"
done
# The real classify step against the stale pair.
node scripts/ci/android-release-compatibility.cjs --base=e48ea94dce92aae3f2f381d4d969c241fbcb1f22 --head=9a4dceee059b1351635d30d919c6904e426998a2 > /tmp/stale-classify.json 2>&1
echo "classify stale pair -> rc=$? $(grep -m1 releaseClass /tmp/stale-classify.json || tail -3 /tmp/stale-classify.json)"
exit 0
