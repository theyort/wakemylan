"""Génère app/static/i18n/{en,de,it,es}.json depuis tools/i18n/translations.tsv
et signale les textes de app/static/i18n/keys.json sans traduction.
Usage : python tools/i18n_extract.py && python tools/i18n_build.py"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LANGS = ["en", "de", "it", "es"]

def unesc(s):
    out, i = [], 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            out.append({"n": "\n", "t": "\t", "\\": "\\"}.get(s[i + 1], s[i + 1])); i += 2
        else:
            out.append(s[i]); i += 1
    return "".join(out)

def main():
    rows = {}
    for n, line in enumerate((ROOT / "tools/i18n/translations.tsv").read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 1 + len(LANGS):
            sys.exit(f"translations.tsv ligne {n} : {len(parts)} colonnes au lieu de {1 + len(LANGS)}")
        rows[unesc(parts[0])] = [unesc(p) for p in parts[1:]]
    for i, lang in enumerate(LANGS):
        data = {k: v[i] for k, v in sorted(rows.items()) if v[i] and v[i] != k}
        (ROOT / f"app/static/i18n/{lang}.json").write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")
    keys = json.loads((ROOT / "app/static/i18n/keys.json").read_text(encoding="utf-8"))
    missing = [k for k in keys if k not in rows]
    print(f"{len(rows)} traductions -> {', '.join(LANGS)} ; {len(missing)} texte(s) extrait(s) sans traduction")
    if "-v" in sys.argv:
        for k in missing:
            print("  ", k[:120])

if __name__ == "__main__":
    main()
