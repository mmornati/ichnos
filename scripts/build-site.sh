#!/usr/bin/env bash
# Build the public site into ./site: the landing page (website/) at the root, the MkDocs
# documentation (docs/) under /docs/.
#   pip install -r requirements-docs.txt && bash scripts/build-site.sh
#   python3 -m http.server -d site 8000
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
rm -rf site
mkdocs build --strict -d site/docs
cp -R website/. site/
for f in index.html css/site.css js/site.js assets/mark.svg assets/favicon.svg docs/index.html docs/404.html; do
  test -f "site/$f" || { echo "missing site/$f" >&2; exit 1; }
done
# The landing page links only to pages that were built.
for href in $(grep -oE 'href="docs/[^"#]*' website/index.html | sed 's/^href="//' | sort -u); do
  test -f "site/${href%/}/index.html" || test -f "site/$href" || { echo "landing links to $href, which was not built" >&2; exit 1; }
done
for v in website/videos/*/script.json; do
  name="$(basename "$(dirname "$v")")"
  test -f "site/videos/$name/timing.js" && test -f "site/videos/$name/audio/en.m4a" || { echo "the $name video is missing its narration" >&2; exit 1; }
done
echo "site/ ready: $(du -sh site | cut -f1)"
