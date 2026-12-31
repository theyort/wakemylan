"""Recense les textes français à traduire (interface + serveur) -> app/static/i18n/keys.json.

Mêmes règles que app/static/js/i18n.js :
- texte statique des modèles Vue (les {{ expr }} deviennent {0}, {1}…) ;
- attributs statiques title / placeholder / aria-label ;
- chaînes littérales du code JS et des expressions (les ${expr} deviennent {0}…) ;
- messages du serveur Python (chaînes et f-strings ; les {expr} deviennent {0}…).
Usage : python tools/i18n_extract.py
"""
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LETTER = re.compile(r"[A-Za-zÀ-ÿ]{2,}")
FRENCH_HINT = re.compile(r"[À-ÿ]|\b(le|la|les|des|du|un|une|et|ou|de|en|à|au|aux|pour|par|sur|dans|est|sont|pas|vos|votre|aucun|aucune|ce|cette|si|ne|avec|sans|tous|toutes|il|elle)\b|^[A-ZÀ-Ý][a-zà-ÿ]+", re.I)

def norm(s):
    # les messages sont assemblés avec " — " et " · " : la clé est le segment sans séparateur
    return re.sub(r"\s+", " ", s).strip().strip("—·").strip()

# textes assemblés par concaténation dans le code (invisibles pour l'extraction automatique)
EXTRA_KEYS = [
    "Accès restreint attribué à {0} utilisateur(s)", "{0} en ligne sur {1}", "au moins {0} facultatif(s)",
    "Modifier {0}", "Cette machine répond sur {0} adresses IP", "facultatifs {0}/{1} en ligne",
    "obligatoires {0}/{1} en ligne", "hors ligne : {0}", "Maintenance : {0}", "réveillé par WoL",
    "dégradé", "tentatives WoL épuisées", "WoL hors plage horaire", "{0} ms", "il y a {0} min", "il y a {0} h",
    "il y a {0} j", "en {0}",
    "chaque jour", "chaque {0}", "{0} j", "{0} (MAC aléatoire)", "{0} (fabricant inconnu)",
    "moniteurs", "ignorés", "{0} / {1} en ligne", "{0}/{1} en ligne",
    "obligatoire", "facultatif", "actif", "active", "inactive", "jamais", "7 j", "30 j", "{0} j {1} h",
    "{0} : hors ligne", "{0} : de nouveau en ligne", "{0} : fonctionne partiellement",
    "seconde", "secondes", "minute", "minutes", "heure", "heures", "jour", "jours",
    "(message vide)", "{0} — champ « {1} » absent : {2}", "{0} = {1} (attendu : {2})",
    "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche",
]

def is_text(s):
    s = norm(s)
    if not s or not LETTER.search(s):
        return False
    if re.fullmatch(r"[\w.\-/:#@]+", s) and not re.search(r"[À-ÿ]", s) and not s[:1].isupper():
        return False                                   # identifiant, classe CSS, chemin…
    if s.startswith(("/", "http", "#", ".", "--", "[")) or re.fullmatch(r"[a-z_]+\.[a-z_.]+", s):
        return False
    if re.fullmatch(r"[Mm][\d.\-][MLHVCSQTAZmlhvcsqtaz0-9.,\s\-]*", s):
        return False                                   # tracé SVG (pictogrammes)
    return True

def is_shown(s):
    """Texte d'un modèle : toujours affiché, donc un mot seul en minuscules (« groupe ») compte aussi."""
    return is_text(s) or (re.fullmatch(r"[a-zà-ÿ]{2,}", norm(s)) is not None and norm(s) != "ms")

# ----------------------------------------------------------------- modèles Vue
def template_parts(tpl):
    """Découpe un modèle : yield ('text', texte avec {n}) et ('attr', valeur) et ('expr', expression)."""
    i, n = 0, len(tpl)
    buf, exprs = [], []
    def flush():
        txt = "".join(buf)
        if norm(re.sub(r"\{\d+\}", "", txt)) and is_shown(re.sub(r"\{\d+\}", " ", txt)):
            out.append(("text", norm(txt)))
        buf.clear(); exprs.clear()
    out = []
    while i < n:
        if tpl.startswith("{{", i):
            j = tpl.index("}}", i + 2)
            expr = tpl[i + 2:j].strip()
            out.append(("expr", expr))
            buf.append("{%d}" % len(exprs)); exprs.append(expr)
            i = j + 2
        elif tpl[i] == "<" and i + 1 < n and (tpl[i + 1].isalpha() or tpl[i + 1] in "/!"):
            flush()
            j, q = i + 1, None
            while j < n:
                c = tpl[j]
                if q:
                    if c == q: q = None
                elif c in "\"'": q = c
                elif c == ">": break
                j += 1
            tag = tpl[i:j + 1]
            for m in re.finditer(r'(\s)([:@]?[\w.\-:]+)(?:="([^"]*)")?', tag):
                name, val = m.group(2), m.group(3)
                if val is None:
                    continue
                if name in ("title", "placeholder", "aria-label", "label") and is_text(val):
                    out.append(("attr", norm(val)))
                elif name.startswith((":", "v-", "@")):
                    out.append(("expr", val))
            i = j + 1
        else:
            buf.append(tpl[i]); i += 1
    flush()
    return out

JS_STR = re.compile(r"""'((?:[^'\\\n]|\\.)*)'|`((?:[^`\\]|\\.)*)`|"((?:[^"\\\n]|\\.)*)\"""")

def js_literals(code):
    for m in JS_STR.finditer(code):
        if m.group(1) is not None:
            s = m.group(1).replace("\\'", "'").replace('\\"', '"')
        elif m.group(3) is not None:
            s = m.group(3).replace('\\"', '"').replace("\\'", "'")
        else:
            body = m.group(2)
            if "<" in body and ">" in body:            # c'est un modèle, traité à part
                continue
            k = [0]
            def sub(_):
                k[0] += 1
                return "{%d}" % (k[0] - 1)
            s = re.sub(r"\$\{(?:[^{}]|\{[^{}]*\})*\}", sub, body).replace("\\n", "\n").replace("\\`", "`")
        if is_text(re.sub(r"\{\d+\}", " ", s)):
            yield norm(s) if "\n" not in s else s.strip()

def scan_js(path, keys):
    src = path.read_text()
    templates = []
    for m in re.finditer(r"template:\s*`((?:[^`\\]|\\.)*)`", src):
        templates.append((m.start(), m.end(), m.group(1).replace("\\'", "'").replace("\\\\", "\\")))
    code = src
    for a, b, _ in reversed(templates):
        code = code[:a] + " " * (b - a) + code[b:]
    for s in js_literals(code):
        keys.setdefault(s, set()).add(path.name)
    for _, _, tpl in templates:
        for kind, val in template_parts(tpl):
            if kind in ("text", "attr"):
                keys.setdefault(val, set()).add(path.name)
            else:
                for s in js_literals(val):
                    keys.setdefault(s, set()).add(path.name)

def scan_html(path, keys):
    src = path.read_text()
    for m in re.finditer(r"<script[^>]*>(.*?)</script>", src, re.S):
        for s in js_literals(m.group(1)):
            keys.setdefault(s, set()).add(path.name)

# ----------------------------------------------------------------- serveur Python
SKIP_CALLS = {"execute", "run", "one", "all", "insert", "update", "getLogger", "strftime", "replace", "split",
              "startswith", "endswith", "join", "get", "setdefault", "fetchone", "debug", "info", "warning",
              "exception", "error", "Field", "glob", "with_suffix", "encode", "decode", "match", "compile",
              "sub", "fullmatch", "search", "finditer", "lstrip", "rstrip", "strip", "format", "load", "loads",
              "dumps", "mkdir", "unlink", "setLevel", "basicConfig", "add_reader", "create_task", "set_cookie",
              "delete_cookie", "headers", "FileResponse", "Response", "token_urlsafe", "request", "post"}

def py_strings(path, keys):
    tree = ast.parse(path.read_text())
    parents = {}
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            parents[ch] = node
    def skipped(node):
        p = parents.get(node)
        while p is not None and not isinstance(p, (ast.stmt,)):
            if isinstance(p, ast.Call):
                f = p.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                if name in SKIP_CALLS:
                    return True
            if isinstance(p, ast.Subscript) and node is getattr(p, "slice", None):
                return True
            p = parents.get(p)
        if isinstance(parents.get(node), ast.Expr):       # docstring
            return True
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr) and not skipped(node):
            parts, k = [], 0
            for v in node.values:
                if isinstance(v, ast.Constant):
                    parts.append(str(v.value))
                else:
                    parts.append("{%d}" % k); k += 1
            s = "".join(parts)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and not skipped(node) \
                and not isinstance(parents.get(node), ast.JoinedStr):
            s = node.value
        else:
            continue
        if "SELECT " in s or "INSERT " in s or "UPDATE " in s or "CREATE " in s or s.startswith(("%", "http")):
            continue
        if is_text(re.sub(r"\{\d+\}", " ", s)) and FRENCH_HINT.search(s):
            keys.setdefault(norm(s), set()).add(path.name)

def main():
    keys = {}
    for p in sorted((ROOT / "app/static/js").rglob("*.js")):
        scan_js(p, keys)
    scan_html(ROOT / "app/static/status.html", keys)
    for p in sorted((ROOT / "app").glob("*.py")):
        py_strings(p, keys)
    for k in EXTRA_KEYS:
        keys.setdefault(k, set()).add("extra")
    keys = {k: v for k, v in keys.items() if k}
    out = {k: sorted(v) for k, v in sorted(keys.items())}
    dest = ROOT / "app/static/i18n/keys.json"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"{len(out)} textes -> {dest.relative_to(ROOT)}")
    if "-v" in sys.argv:
        for k, v in out.items():
            print(f"{','.join(v)[:22]:<22} {k[:110]}")

if __name__ == "__main__":
    main()
