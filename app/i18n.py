"""Traductions côté serveur (notifications ntfy / Pushover), avec les mêmes dictionnaires que
l'interface : app/static/i18n/<langue>.json, le texte français servant de clé.
Une clé contenant {0}, {1}… est un motif pour les textes dynamiques."""
import json
import logging
import re
from functools import lru_cache

from .config import STATIC_DIR

log = logging.getLogger(__name__)

LANGS = {"fr": "Français", "en": "English", "de": "Deutsch", "it": "Italiano", "es": "Español"}
SEPARATORS = (" — ", " · ", "\n")
LETTERS = re.compile(r"[A-Za-zÀ-ÿ]")


@lru_cache(maxsize=None)
def _load(lang: str):
    try:
        data = json.loads((STATIC_DIR / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.warning("Traductions %s indisponibles : %s", lang, e)
        return {}, []
    patterns = []
    for k, v in data.items():
        if not isinstance(v, str) or not re.search(r"\{\d+\}", k):
            continue
        order = []
        def repl(m):
            order.append(int(m.group(1)))
            return r"([\s\S]+?)"
        rx = re.sub(r"\\\{(\d+)\\\}", repl, re.escape(k))
        patterns.append((re.compile("^" + rx + "$"), v, order, len(re.sub(r"\{\d+\}", "", k)), k))
    patterns.sort(key=lambda p: -p[3])
    return data, patterns


MAX_TEXT = 1000


def tx(text: str, lang: str) -> str:
    """Traduit un texte français (correspondance exacte, motif, puis morceau par morceau)."""
    # (texte démesuré : rendu tel quel, la recherche des motifs serait beaucoup trop longue)
    if (lang == "fr" or lang not in LANGS or not isinstance(text, str) or len(text) > MAX_TEXT
            or not LETTERS.search(text)):
        return text
    return _tx(text, lang)


@lru_cache(maxsize=4096)            # mêmes messages répétés (états MQTT, notifications) : calcul une fois
def _tx(text: str, lang: str) -> str:
    data, patterns = _load(lang)
    s = text.strip()
    if not s:
        return text
    lead, trail = text[:text.index(s)], text[text.index(s) + len(s):]
    if s in data:
        return lead + data[s] + trail
    for rx, out, order, _, key in patterns:
        m = rx.match(s)
        if m:
            vals = {idx: m.group(j + 1) for j, idx in enumerate(order)}
            # une valeur ne doit pas déborder sur un séparateur absent du motif lui-même
            if any(sep in v and sep not in key for v in vals.values() for sep in SEPARATORS):
                continue
            return lead + re.sub(r"\{(\d+)\}", lambda g: tx(vals.get(int(g.group(1)), ""), lang), out) + trail
    for sep in SEPARATORS:
        if sep in s:
            return lead + sep.join(tx(part, lang) for part in s.split(sep)) + trail
    if ", " in s:                                   # dernier recours : listes (« lundi, mardi »)
        parts = s.split(", ")
        tr = [tx(p, lang) for p in parts]
        if tr != parts:
            return lead + ", ".join(tr) + trail
    return text
