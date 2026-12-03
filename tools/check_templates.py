"""Vérifie les modèles Vue écrits dans des chaînes JavaScript (template: `...`).

Piège : dans un modèle, une chaîne Vue contenant une apostrophe doit s'écrire 'l\\'heure' dans le
fichier (barre oblique doublée) ; avec une seule barre, JavaScript la consomme et Vue ne peut plus
compiler le modèle (page blanche). Usage : python tools/check_templates.py  (code retour 1 si erreur)
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
errors = 0
for f in sorted((ROOT / "app/static/js").rglob("*.js")):
    src = f.read_text(encoding="utf-8")
    for m in re.finditer(r"template:\s*`((?:[^`\\]|\\.)*)`", src, re.S):
        for mm in re.finditer(r"(?<!\\)\\'", m.group(1)):
            line = src[:m.start(1) + mm.start()].count("\n") + 1
            print(f"{f.relative_to(ROOT)}:{line}: apostrophe mal échappée dans un modèle (écrire \\\\')")
            errors += 1
print(f"{errors} erreur(s)" if errors else "Modèles : aucune apostrophe mal échappée")
sys.exit(1 if errors else 0)
