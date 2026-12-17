"""Visão: leitura dos orbes, geometria relativa à área do jogo, detecção automática,
modelos do HUD e perfis de calibração por resolução (imagens geradas no PC do usuário)."""
import json
import os
import time

import mss.tools
import numpy as np

from .paths import CAL_DIR
from .winapi import game_geometry

EXP_FRAC = {"life": 0.1308, "mana": 0.1219}  # altura do líquido cheio / altura da área do jogo
# trecho fixo do HUD (estátua ao lado do orbe) em múltiplos do raio: (x1, x2, y1, y2) a partir do centro
PATCH_K = {"life": (-1.68, -1.07, -0.83, 0.90), "mana": (1.02, 1.58, 0.30, 1.12)}

def life_mask(p):
    b, g, r = (p[..., i].astype(int) for i in range(3))
    return (r > 55) & (r > 2.2 * g) & (r > 2.2 * b) & (g < 70)


def mana_mask(p):
    b, g, r = (p[..., i].astype(int) for i in range(3))
    return (b > 90) & (b > 2.2 * r) & (b > 1.15 * g)


MASKS = {"life": life_mask, "mana": mana_mask}


def fill_rows(pixels, kind):
    if pixels.size == 0:
        return 0
    return int((MASKS[kind](pixels).mean(axis=1) >= 0.5).sum())


def longest_run(idx):
    best = (0, 0, 0)
    start = prev = int(idx[0])
    for v in idx[1:]:
        v = int(v)
        if v != prev + 1:
            if prev - start + 1 > best[0]:
                best = (prev - start + 1, start, prev)
            start = v
        prev = v
    if prev - start + 1 > best[0]:
        best = (prev - start + 1, start, prev)
    return best


# ---------------------------------------------------------------------- geometria (qualquer resolução)
def box_in_frame(rel, kind, W, H, ref_h):
    """Caixa relativa (cantos + escala pela altura) -> pixels dentro da área do jogo (W x H)."""
    s = H / float(ref_h)
    bx = 0 if kind == "life" else W
    x1, y1, x2, y2 = rel
    X1, X2 = int(bx + x1 * s), int(bx + x2 * s)
    Y1, Y2 = int(H + y1 * s), int(H + y2 * s)
    X1, Y1 = max(0, min(X1, W - 3)), max(0, min(Y1, H - 3))
    X2, Y2 = min(W, max(X2, X1 + 2)), min(H, max(Y2, Y1 + 2))
    return [X1, Y1, X2, Y2]


def grab_rect(sct, rect):
    left, top, w, h = rect
    return np.array(sct.grab({"left": int(left), "top": int(top), "width": int(w), "height": int(h)}))


def client_rect(hwnd, mon):
    """Área do jogo na tela (sem barra de título/bordas). Sem janela: o monitor inteiro."""
    g = game_geometry(hwnd) if hwnd else None
    if g and g["cw"] > 300 and g["ch"] > 200:
        return (g["cx"], g["cy"], g["cw"], g["ch"])
    return (mon["left"], mon["top"], mon["width"], mon["height"])


SCALES = (1.0, 0.9, 1.1, 0.8, 1.25, 0.7, 1.5)  # escalas de interface testadas (1.0 = padrão do jogo)


def detect_orb(frame, kind, s=1.0):
    """Acha o orbe na área do jogo para a escala de interface s. Retorna ROI/trecho do HUD em pixels."""
    H, W = frame.shape[:2]
    exp = EXP_FRAC[kind] * H * s
    y0 = max(0, int(H - 0.20 * H * s))
    if kind == "life":
        x0, x1 = int(0.03 * H * s), int(0.20 * H * s)
    else:
        x0, x1 = W - int(0.20 * H * s), W - int(0.03 * H * s)
    m = MASKS[kind](frame[y0:H, x0:x1])
    cols = m.sum(axis=0)
    if cols.size == 0 or cols.max() < exp * 0.12:
        return None
    cx = int(np.convolve(cols, np.ones(9) / 9.0, "same").argmax())
    hw = max(4, int(0.0065 * H * s))
    band = m[:, max(0, cx - hw):cx + hw + 1]
    idx = np.where(band.mean(axis=1) >= 0.5)[0]
    if len(idx) == 0:
        return None
    n, start, end = longest_run(idx)
    bottom = y0 + end
    if bottom < H - 0.10 * H * s or n < 6:
        return None
    full = n >= 0.85 * exp and start > 0  # start > 0: não foi cortado pelo topo da região de busca
    top = y0 + start if full else bottom - int(exp)
    pad_t, pad_b = int(0.12 * exp), int(0.03 * exp) + 2
    r = exp / 2.0
    ccx, ccy = x0 + cx, bottom - r
    k = PATCH_K[kind]
    return {"roi": [x0 + cx - hw, top - pad_t, x0 + cx + hw + 1, bottom + pad_b],
            "full_rows": int(n if full else exp), "exact": bool(full), "cx": ccx, "bottom": bottom,
            "r": r, "scale": s, "q": abs(n / exp - 1.0) if full else 9.0,
            "patch": [int(ccx + k[0] * r), int(ccy + k[2] * r), int(ccx + k[1] * r), int(ccy + k[3] * r)]}


def detect_both(frame):
    """Procura os dois orbes testando várias escalas de interface; escolhe a que melhor se encaixa."""
    H = frame.shape[0]
    best = None
    for s in SCALES:
        life, mana = detect_orb(frame, "life", s), detect_orb(frame, "mana", s)
        if life is None or mana is None or abs(life["bottom"] - mana["bottom"]) > 0.04 * H * max(s, 1.0):
            continue
        exact = life["exact"] and mana["exact"] and life["q"] < 0.15 and mana["q"] < 0.15
        cand = (0 if exact else 1, (life["q"] + mana["q"]) if exact else abs(s - 1.0), {"life": life, "mana": mana})
        if best is None or cand[:2] < best[:2]:
            best = cand
    return best[2] if best else None




def thumb(gray, h=24, w=12):
    ri = np.linspace(0, gray.shape[0], h + 1).astype(int)
    ci = np.linspace(0, gray.shape[1], w + 1).astype(int)
    s = np.add.reduceat(np.add.reduceat(gray, ri[:-1], axis=0), ci[:-1], axis=1)
    return s / np.outer(np.diff(ri), np.diff(ci))


def patch_vec(pixels):
    """BGRA -> miniatura em cinza (independe da resolução)."""
    if pixels.shape[0] < 24 or pixels.shape[1] < 12:
        return None
    p = pixels[..., :3].astype(np.float32)
    return thumb(0.114 * p[..., 0] + 0.587 * p[..., 1] + 0.299 * p[..., 2])


def corr(a, b):
    a, b = a.ravel() - a.mean(), b.ravel() - b.mean()
    d = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d > 1e-6 else 0.0


def profile_dir(key):
    return os.path.join(CAL_DIR, key)


def save_png(bgra, path):
    try:
        rgb = np.ascontiguousarray(bgra[..., [2, 1, 0]])
        mss.tools.to_png(rgb.tobytes(), (rgb.shape[1], rgb.shape[0]), output=path)
    except Exception:
        pass


def draw_box(arr, box, color, th=2):
    x1, y1, x2, y2 = box
    h, w = arr.shape[:2]
    x1, x2, y1, y2 = max(0, x1), min(w, x2), max(0, y1), min(h, y2)
    arr[y1:min(h, y1 + th), x1:x2] = color
    arr[max(0, y2 - th):y2, x1:x2] = color
    arr[y1:y2, x1:min(w, x1 + th)] = color
    arr[y1:y2, max(0, x2 - th):x2] = color


def load_templates(key):
    try:
        z = np.load(os.path.join(profile_dir(key), "hud_template.npz"))
        return {"life": z["life"], "mana": z["mana"]}
    except Exception:
        return {}


def capture_templates(frame, cfg, key):
    """Grava o modelo do HUD (e as imagens dos trechos) no perfil desta resolução."""
    H, W = frame.shape[:2]
    d = profile_dir(key)
    os.makedirs(d, exist_ok=True)
    tpl = {}
    for kind, name in (("life", "vida"), ("mana", "mana")):
        x1, y1, x2, y2 = box_in_frame(cfg[kind]["patch"], kind, W, H, cfg["ref_h"])
        crop = frame[y1:y2, x1:x2]
        v = patch_vec(crop)
        if v is not None and float(v.std()) > 4:
            tpl[kind] = v
            save_png(crop, os.path.join(d, f"hud_{name}.png"))
    if len(tpl) == 2:
        try:
            np.savez(os.path.join(d, "hud_template.npz"), life=tpl["life"], mana=tpl["mana"])
        except Exception:
            pass
        return tpl
    return {}


def save_profile(cfg, key, frame=None, found=None):
    """perfil.json (geometria) + imagens da calibração desta resolução, geradas neste computador."""
    d = profile_dir(key)
    os.makedirs(d, exist_ok=True)
    data = {"criado_em": time.strftime("%Y-%m-%d %H:%M:%S"), "area_do_jogo": key, "ref_h": cfg["ref_h"]}
    for kind in ("life", "mana"):
        data[kind] = {k: cfg[kind][k] for k in ("roi", "patch", "full_rows")}
    try:
        with open(os.path.join(d, "perfil.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        return
    if frame is None or found is None:
        return
    H, W = frame.shape[:2]
    for kind, name in (("life", "vida"), ("mana", "mana")):
        r = found[kind]
        rad = r["r"]
        x1, x2 = int(max(0, r["cx"] - 1.3 * rad)), int(min(W, r["cx"] + 1.3 * rad))
        y1, y2 = int(max(0, r["bottom"] - 2.3 * rad)), int(min(H, r["bottom"] + 0.3 * rad))
        save_png(frame[y1:y2, x1:x2], os.path.join(d, f"{name}_orbe.png"))
    y0 = int(H * 0.65)
    prev = frame[y0:].copy()
    for kind, col in (("life", (255, 255, 0, 255)), ("mana", (0, 255, 0, 255))):
        for k2, c2 in (("roi", col), ("patch", (0, 235, 255, 255))):
            x1, y1, x2, y2 = box_in_frame(cfg[kind][k2], kind, W, H, cfg["ref_h"])
            draw_box(prev, [x1, y1 - y0, x2, y2 - y0], c2)
    save_png(prev, os.path.join(d, "previa.png"))


def load_profile(key):
    try:
        with open(os.path.join(profile_dir(key), "perfil.json"), "r", encoding="utf-8") as f:
            d = json.load(f)
        if d["ref_h"] and all(k in d[kind] for kind in ("life", "mana") for k in ("roi", "patch", "full_rows")):
            return d
    except Exception:
        pass
    return None


