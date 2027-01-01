#!/usr/bin/env bash
# Check that every non-merge commit in BASE..HEAD carries a Developer Certificate
# of Origin sign-off from its author: "Signed-off-by: Name <author email>".
# Usage: scripts/check_dco.sh <base-sha> <head-sha>
set -euo pipefail

base=${1:?usage: check_dco.sh <base-sha> <head-sha>}
head=${2:?usage: check_dco.sh <base-sha> <head-sha>}

missing=0
checked=0
while read -r commit; do
  [ -n "$commit" ] || continue
  checked=$((checked + 1))
  author_email=$(git log -1 --format='%ae' "$commit" | tr '[:upper:]' '[:lower:]')
  signoffs=$(git log -1 --format='%(trailers:key=Signed-off-by,valueonly)' "$commit" | tr '[:upper:]' '[:lower:]')
  if ! grep -qF "<${author_email}>" <<<"$signoffs"; then
    missing=$((missing + 1))
    echo "::error::$(git log -1 --format='%h %s' "$commit") has no Signed-off-by line for its author <${author_email}>."
  fi
done < <(git rev-list --no-merges "${base}..${head}")

if [ "$missing" -gt 0 ]; then
  cat <<'EOF'

Every commit needs a sign-off that certifies the Developer Certificate of Origin
(https://developercertificate.org/). Add it to all commits of this branch with:

    git rebase --signoff origin/main
    git push --force-with-lease

For new commits, use "git commit -s". See CONTRIBUTING.md.
EOF
  exit 1
fi
echo "All ${checked} commits are signed off."
