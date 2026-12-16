#!/usr/bin/env bash
# Publish the newest dist/*.deb to the APT repository on GitHub Pages (the gh-pages branch).
# Run after ./packaging/build-deb.sh, on the computer that holds the signing key.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export GNUPGHOME="${SIGN_HOME:-$HOME/.config/surface-companion-signing}"
key="${SIGN_KEY:-$(gpg --list-secret-keys --with-colons | awk -F: '/^fpr/{print $10; exit}')}"
[[ -n $key ]] || { echo "no signing key in $GNUPGHOME" >&2; exit 1; }
cmp -s <(gpg --export "$key") "$here/data/surface-companion-archive.gpg" || {
  echo "the key in $GNUPGHOME is not the one installed copies trust (data/surface-companion-archive.gpg)" >&2; exit 1; }

work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
SIGN_KEY="$key" "$here/packaging/build-repo.sh" "$work/site/apt"
touch "$work/site/.nojekyll"
printf '<!doctype html><title>Surface Companion updates</title><p>APT repository for <a href="%s">Surface Companion</a>.\n' \
  "https://github.com/Madmaxx636/surface-companion" > "$work/site/index.html"
cd "$work/site"
git init -q -b gh-pages
git config user.name "$(git -C "$here" config user.name)"
git config user.email "$(git -C "$here" config user.email)"
git add -A
git commit -qm "Update repository"
git push -qf "$(git -C "$here" remote get-url origin)" gh-pages     # one commit: old packages don't pile up
echo "published"
