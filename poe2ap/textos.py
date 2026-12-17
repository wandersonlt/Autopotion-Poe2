"""Textos da interface (textos.json). Uso: T("menus.pocoes.titulo") ou T("principal.contador", vida=1, mana=2)."""
import json
import os

from .paths import PKG_DIR

_DATA = {}


def _load():
    global _DATA
    try:
        with open(os.path.join(PKG_DIR, "textos.json"), "r", encoding="utf-8") as f:
            _DATA = json.load(f)
    except Exception:
        _DATA = {}


def raw(dotted, default=None):
    cur = _DATA
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def T(dotted, **fmt):
    v = raw(dotted, dotted)
    if isinstance(v, str) and fmt:
        try:
            return v.format(**fmt)
        except (KeyError, IndexError):
            return v
    return v


_load()
