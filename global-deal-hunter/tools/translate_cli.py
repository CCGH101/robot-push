#!/usr/bin/env python3
"""Child-process translator for src/translate.py.

Runs ONLY under .venv-translate/bin/python (needs ctranslate2 +
sentencepiece); the main bot never imports it. Protocol: one JSON
object on stdin, {"items": [{"key", "text", "lang"}]}, one JSON
object on stdout, {"results": [{"key", "zh"}]}. Per-item failures
just omit that item; the parent validates and caches results.

Models live in ../models/<pair>/ (model/ + sentencepiece.model),
fetched by tools/setup_translate.sh. English goes en->zh
directly; German pivots de->en->zh (Argos publishes no de->zh
package). Pre/post-processing comes from src.translate so the
rules exist in exactly one place.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.translate import prep_money, clean_output  # noqa: E402

import ctranslate2  # noqa: E402
import sentencepiece as spm  # noqa: E402

_cache = {}


def load(pair):
    if pair in _cache:
        return _cache[pair]
    d = os.path.join(ROOT, "models", pair)
    tr = ctranslate2.Translator(
        os.path.join(d, "model"), device="cpu", compute_type="int8",
        inter_threads=1, intra_threads=4)
    sp = spm.SentencePieceProcessor(
        model_file=os.path.join(d, "sentencepiece.model"))
    _cache[pair] = (tr, sp)
    return _cache[pair]


def run(pair, text):
    tr, sp = load(pair)
    toks = sp.encode(text, out_type=str)
    res = tr.translate_batch([toks], beam_size=4,
                             max_decoding_length=140)
    return sp.decode(res[0].hypotheses[0])


def translate_one(text, lang):
    t = prep_money(text)
    if lang == "de":
        t = run("de_en", t)
    return clean_output(run("en_zh", t))


def main():
    data = json.loads(sys.stdin.read())
    results = []
    for it in data.get("items", []):
        try:
            zh = translate_one(it.get("text", ""), it.get("lang", "en"))
        except Exception as exc:  # one bad title must not sink the batch
            print(f"item {it.get('key')}: {type(exc).__name__}: {exc}",
                  file=sys.stderr)
            continue
        if zh:
            results.append({"key": it.get("key"), "zh": zh})
    json.dump({"results": results}, sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
