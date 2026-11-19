#!/bin/bash
# One-time setup for offline title translation (EN/DE -> ZH).
# Creates .venv-translate/ (ctranslate2 + sentencepiece) and
# downloads the Argos OPUS-MT models into models/ (~240 MB total).
# Both are gitignored - the repo stays code-only. Without this
# setup the bot still runs; titles are simply pushed untranslated.
# Re-run after a VM replacement (the venv does not survive one;
# models/ under ~/workspace does).
set -e
cd "$(dirname "$0")/.."

if [ ! -x .venv-translate/bin/python ]; then
  python3 -m venv .venv-translate
  .venv-translate/bin/pip install -q ctranslate2 sentencepiece
fi

fetch_model() {  # $1 = pair dir name, $2 = argosmodel URL
  if [ -f "models/$1/sentencepiece.model" ]; then
    echo "models/$1 already present, skipped"
    return
  fi
  echo "downloading $1 ..."
  tmp="$(mktemp -d)"
  curl -sL -o "$tmp/m.argosmodel" "$2"
  python3 - "$tmp" "$1" <<'EOF'
import os, sys, zipfile
tmp, pair = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(os.path.join(tmp, "m.argosmodel")) as z:
    z.extractall(tmp)
inner = [d for d in os.listdir(tmp)
         if os.path.isdir(os.path.join(tmp, d))][0]
src = os.path.join(tmp, inner)
dst = os.path.join("models", pair)
os.makedirs(dst, exist_ok=True)
os.replace(os.path.join(src, "model"), os.path.join(dst, "model"))
os.replace(os.path.join(src, "sentencepiece.model"),
           os.path.join(dst, "sentencepiece.model"))
EOF
  rm -rf "$tmp"
}

fetch_model en_zh https://argos-net.com/v1/translate-en_zh-1_9.argosmodel
fetch_model de_en https://argos-net.com/v1/translate-de_en-1_3.argosmodel

echo '{"items":[{"key":"t","text":"Apple Watch SE 3 - $100 off at Walmart","lang":"en"}]}' \
  | .venv-translate/bin/python tools/translate_cli.py
echo
echo "translate setup OK"
