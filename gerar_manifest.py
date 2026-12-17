"""Gera o manifest.json (lista de arquivos + hash). RODE ANTES DE SUBIR PARA O GITHUB:

    python gerar_manifest.py

Depois suba TUDO junto: poe2_autopotion_gui.py, manifest.json, gerar_manifest.py e a pasta poe2ap\\.
A versão que o programa mostra/compara é a de poe2ap\\version.py (aumente-a a cada mudança)."""
import hashlib
import json
import os
import re

ROOT = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(ROOT, "poe2ap")
TEXT_EXT = (".py", ".json", ".txt", ".md")
INCLUIR = TEXT_EXT + (".png", ".ico")


def sha(rel, data):
    if rel.endswith(TEXT_EXT):
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


files = {}
for dp, dn, fn in os.walk(PKG):
    dn[:] = sorted(d for d in dn if d != "__pycache__")
    for f in sorted(fn):
        if f.endswith(INCLUIR):
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
            with open(full, "rb") as fh:
                files[rel] = sha(rel, fh.read())

with open(os.path.join(PKG, "version.py"), encoding="utf-8") as fh:
    version = re.search(r'__version__\s*=\s*"([\d.]+)"', fh.read()).group(1)

with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as fh:
    json.dump({"version": version, "min_api": 1, "files": files}, fh, indent=2, ensure_ascii=False)
print(f"manifest.json gerado: versão {version}, {len(files)} arquivos")
