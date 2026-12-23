"""Régénère requirements.txt : versions exactes de toutes les dépendances (directes et indirectes)
installées dans l'environnement courant, en partant de requirements.in.

Les outils installés à côté (pyflakes, etc.) ne sont pas repris : seul l'arbre des dépendances
de l'application l'est. Usage : .venv/bin/python tools/freeze_deps.py
"""
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from pip._vendor.packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
HEADER = """# Versions exactes de toutes les dépendances (directes et indirectes), testées ensemble.
# Installé par deploy/install.sh et par l'image Docker, et lu par GitHub (alertes de sécurité Dependabot).
# Fichier produit par tools/freeze_deps.py à partir de requirements.in : ne pas le modifier à la main.
# Pour mettre à jour : voir « Dépendances » dans le README.
"""


def main():
    seen: dict[str, set] = {}
    missing = []

    def walk(spec: str, extras=("",)):
        r = Requirement(spec)
        if r.marker and not any(r.marker.evaluate({"extra": e}) for e in extras):
            return
        try:
            d = distribution(r.name)
        except PackageNotFoundError:
            missing.append(spec)
            return
        key = d.metadata["Name"]
        if key in seen and not set(r.extras) - seen[key]:
            return
        seen.setdefault(key, set()).update(r.extras)
        for sub in d.requires or []:
            walk(sub, tuple(r.extras) + ("",))

    for line in (ROOT / "requirements.in").read_text().splitlines():
        line = line.split("#")[0].strip()
        if line:
            walk(line)
    if missing:
        raise SystemExit("Dépendances non installées : " + ", ".join(missing))
    pins = [f"{k}=={distribution(k).version}" for k in sorted(seen, key=str.lower)]
    (ROOT / "requirements.txt").write_text(HEADER + "\n".join(pins) + "\n")
    print(f"requirements.txt : {len(pins)} paquets")


if __name__ == "__main__":
    main()
