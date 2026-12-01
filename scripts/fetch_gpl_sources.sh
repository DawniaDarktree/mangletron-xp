#!/bin/bash
# Download the corresponding source of every GPL/LGPL/MPL part bundled in Mangletron XP.app, at the exact
# revisions pinned in packaging/sources.json, into one folder you can zip and attach to the itch.io page
# (the GPL asks the distributor to provide the source, not only to point at someone else's server).
#
#   scripts/fetch_gpl_sources.sh [OUT_DIR]      # default OUT_DIR = previews/90/gpl-sources
#   scripts/fetch_gpl_sources.sh --list         # only print the URLs (no download)
#   scripts/fetch_gpl_sources.sh --check        # HEAD-request every URL and report which resolve (no download)
#
# Downloads roughly 150 MB in total; nothing is unpacked, altered or re-hosted by this script.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
MODE=fetch
OUT="./gpl-sources"
case "${1:-}" in
  --list) MODE=list ;;
  --check) MODE=check ;;
  "") ;;
  *) OUT="$1" ;;
esac

# name<TAB>url per line, read from the pins so the two can never disagree
urls() {
  /usr/bin/python3 - "$REPO/packaging/sources.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
for name, c in d["cores"].items():
    print("%s-%s.zip\t%s/archive/%s.zip" % (name, c["commit"][:12], c["repo"], c["commit"]))
for name, p in d["programs"].items():
    print("%s-%s%s\t%s" % (name, p["version"], ".tar.xz" if p["source"].endswith(".xz") else ".tar.gz", p["source"]))
p = d["runtime"]["pygame"]
print("pygame-%s.zip\t%s" % (p["version"], p["source"]))
PY
}

case "$MODE" in
  list) urls ;;
  check)
    while IFS=$'\t' read -r name url; do
      code="$(curl -sIL --max-time 40 -o /dev/null -w '%{http_code}' "$url" || echo 000)"
      printf '%s  %-40s %s\n' "$code" "$name" "$url"
    done < <(urls) ;;
  fetch)
    mkdir -p "$OUT"
    while IFS=$'\t' read -r name url; do
      if [ -s "$OUT/$name" ]; then echo "have   $name"; continue; fi
      echo "fetch  $name"
      curl -sL --fail --max-time 900 -o "$OUT/$name.part" "$url" && mv "$OUT/$name.part" "$OUT/$name"
    done < <(urls)
    cp "$REPO/packaging/licences/SOURCES.txt" "$OUT/SOURCES.txt"
    (cd "$OUT" && shasum -a 256 -- * > SHA256SUMS.txt)
    echo "sources in: $OUT"; du -sh "$OUT" ;;
esac
