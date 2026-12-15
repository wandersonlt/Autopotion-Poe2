"""
Auto Potion PoE2 - interface gráfica (leitura de tela, nada é injetado no jogo).

v1.4: pasta do programa ao lado do .exe (config, calibração por resolução com imagens, logs, backups).
v1.3:
  * Funciona em qualquer resolução/proporção, em janela, borderless ou tela cheia: os recortes são
    relativos à área do jogo (cantos + escala pela altura), não a pixels fixos do monitor.
  * Se não reconhecer os orbes/HUD, o programa AVISA na tela ("ajustando, aguarde") e faz o ajuste sozinho.
  * Bandeja do sistema feita só com ctypes (não exige bibliotecas novas no .exe).
"""
import base64
import copy
import ctypes
import gc
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
from collections import deque
from ctypes import wintypes
from tkinter import messagebox, ttk

import mss
import mss.tools
import numpy as np

try:  # opcional: o .exe antigo pode não trazer este módulo
    import tkinter.font as tkfont
except Exception:
    tkfont = None

APP_VERSION = "1.4.0"
LAUNCHER_API = 1  # versão mínima do .exe/launcher que esta versão exige (1 = qualquer .exe já gerado)
RUNNING_API = int(os.environ.get("POE2AP_LAUNCHER_API", "1"))  # versão do launcher que está rodando
APP_NAME = "PoE2AutoPotion"
# O launcher (se houver) guarda update_config.json em POE2AP_DATA; é lá que ele lê a fonte das atualizações.
LAUNCHER_DIR = os.environ.get("POE2AP_DATA") or ""


def _writable(path):
    try:
        os.makedirs(path, exist_ok=True)
        t = os.path.join(path, ".w")
        with open(t, "w"):
            pass
        os.remove(t)
        return True
    except OSError:
        return False


def resolve_home():
    """Pasta do programa: criada AO LADO DO .exe na primeira execução (ou ao lado do script)."""
    if getattr(sys, "frozen", False):
        cand = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), APP_NAME)
        if _writable(cand):
            return cand
    if LAUNCHER_DIR and _writable(LAUNCHER_DIR):
        return LAUNCHER_DIR
    here = os.path.dirname(os.path.abspath(__file__))
    cand = os.path.join(here, APP_NAME)
    return cand if _writable(cand) else here


HOME = resolve_home()
LAUNCHER_DIR = LAUNCHER_DIR or HOME
CONFIG_DIR = os.path.join(HOME, "config")
CAL_DIR = os.path.join(HOME, "calibracao")
LOG_DIR = os.path.join(HOME, "logs")
BACKUP_DIR = os.path.join(HOME, "backups")
for _d in (CONFIG_DIR, CAL_DIR, LOG_DIR, BACKUP_DIR):
    os.makedirs(_d, exist_ok=True)
DATA_DIR = HOME
CFG_PATH = os.path.join(CONFIG_DIR, "config.json")
UPDATE_CFG_PATH = os.path.join(LAUNCHER_DIR, "update_config.json")
LOG_PATH = os.path.join(LOG_DIR, "app.log")
SELF_PATH = os.path.abspath(__file__)

README = """PoE2 Auto Potion - pasta do programa
====================================
Esta pasta foi criada automaticamente na primeira execução, ao lado do .exe.

config\\config.json     suas configurações (poções, teclas, HUD...)
calibracao\\<LxA>\\     uma pasta por resolução da área do jogo (ex.: 1920x1017), gerada NESTE computador:
    perfil.json          geometria reconhecida nessa resolução
    previa.png           prévia com os recortes desenhados
    vida_orbe.png / mana_orbe.png   imagens dos orbes usadas na calibração
    hud_vida.png / hud_mana.png     trechos fixos do HUD (detectam janelas abertas por cima)
    hud_template.npz     modelo gerado a partir das imagens acima
logs\\app.log           registro de eventos
backups\\               cópias de segurança (configuração e versões anteriores do programa)
update_config.json      fonte das atualizações

As atualizações trocam apenas o programa: esta pasta e tudo dentro dela é preservado.
Para refazer a calibração de uma resolução, apague a pasta dela ou use Calibração > Ajustar.
"""


def ensure_readme():
    p = os.path.join(HOME, "LEIA-ME.txt")
    if not os.path.exists(p):
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write(README)
        except OSError:
            pass


def migrate_legacy():
    """Traz a configuração de versões anteriores (pasta antiga em %APPDATA% ou ao lado do script)."""
    if os.path.exists(CFG_PATH):
        return
    cands = [os.path.join(LAUNCHER_DIR, "config.json"),
             os.path.join(os.environ.get("APPDATA", ""), APP_NAME, "config.json"),
             os.path.join(os.path.dirname(SELF_PATH), "config.json")]
    for c in cands:
        if c and os.path.isfile(c):
            try:
                shutil.copyfile(c, CFG_PATH)
            except OSError:
                pass
            break


def _prune(folder, prefix, keep):
    try:
        files = sorted((os.path.join(folder, f) for f in os.listdir(folder) if f.startswith(prefix)),
                       key=os.path.getmtime, reverse=True)
        for old in files[keep:]:
            os.remove(old)
    except OSError:
        pass


def backup_config():
    """Uma cópia por dia da configuração (guarda as 5 mais recentes)."""
    if not os.path.exists(CFG_PATH):
        return
    dst = os.path.join(BACKUP_DIR, f"config_{time.strftime('%Y%m%d')}.json")
    if not os.path.exists(dst):
        try:
            shutil.copyfile(CFG_PATH, dst)
        except OSError:
            return
        _prune(BACKUP_DIR, "config_", 5)


def append_log(lines):
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 300_000:
            os.replace(LOG_PATH, LOG_PATH + ".1")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


# Geometria "relativa à área do jogo": x medido a partir da borda esquerda (vida) ou direita (mana),
# y medido a partir da borda de baixo; tudo na escala de ref_h (altura da área do jogo na calibração).
DEFAULT = {
    "monitor": "auto",              # "auto" (monitor onde o jogo está) ou índice do mss (1, 2, ...)
    "fallback_monitor": 2,
    "window_title": "Path of Exile 2",
    "require_focus": True,
    "toggle_key": "F8",
    "poll_ms": 15,                  # intervalo de leitura com o jogo em foco
    "idle_poll_ms": 150,            # intervalo quando o jogo não está em foco (só atualiza os medidores)
    "confirm_reads": 2,             # leituras seguidas abaixo do limite antes de apertar a tecla
    "topmost": False,
    "auto_start": False,            # ligar o bot ao abrir o programa
    "hud_check": True,              # só usar poções se os orbes/HUD estiverem visíveis (sem janelas por cima)
    "hud_corr_min": 0.6,            # semelhança mínima com o modelo do HUD (0 a 1)
    "hud_overlay": True,            # HUD sobre a barra de título do jogo
    "hud_show_log": True,           # mostrar o último evento do log no HUD
    "hud_alpha": 92,                # opacidade do HUD (40 a 100)
    "float_topmost": True,          # menus flutuantes sempre no topo
    "min_to_tray": True,            # minimizar vai para a bandeja
    "win_pos": {},                  # posição lembrada de cada menu flutuante
    "roi_mode": "client",
    "ref_h": 1017,
    "life": {"roi": [118, -175, 132, -30], "patch": [14, -155, 54, -40], "full_rows": 132,
             "threshold": 85, "key": "1", "cooldown": 0.6},
    "mana": {"roi": [-125, -175, -111, -40], "patch": [-57, -90, -22, -40], "full_rows": 124,
             "threshold": 50, "key": "2", "cooldown": 0.6},
}

EXP_FRAC = {"life": 0.1308, "mana": 0.1219}  # altura do líquido cheio / altura da área do jogo
# trecho fixo do HUD (estátua ao lado do orbe) em múltiplos do raio: (x1, x2, y1, y2) a partir do centro
PATCH_K = {"life": (-1.68, -1.07, -0.83, 0.90), "mana": (1.02, 1.58, 0.30, 1.12)}
SCANCODES = {"1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06}
FKEYS = {f"F{i}": 0x6F + i for i in range(5, 13)}


# ====================================================================== config
def load_cfg():
    """Retorna (config, precisa_ajustar). Configs antigas (pixels fixos) são migradas e pedem ajuste."""
    cfg = copy.deepcopy(DEFAULT)
    legacy = False  # arquivo existente de versão antiga (recortes em pixels fixos)?
    if os.path.exists(CFG_PATH):
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                user = json.load(f)
            legacy = user.get("roi_mode") != "client"
            for k, v in user.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except Exception:
            pass
    needs = False
    if legacy:
        for k in ("life", "mana"):
            for key in ("roi", "patch", "full_rows"):
                cfg[k][key] = copy.deepcopy(DEFAULT[k][key])
        cfg["ref_h"], cfg["roi_mode"] = DEFAULT["ref_h"], "client"
        cfg.pop("calib_res", None)
        needs = True
    return cfg, needs


def save_cfg(cfg):
    try:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


def load_update_cfg():
    cfg = {"update_source": "", "auto_update": True, "skip_version": ""}
    try:
        with open(UPDATE_CFG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def save_update_cfg(cfg):
    try:
        with open(UPDATE_CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


# ====================================================================== atualização
def version_of(text):
    m = re.search(r'^APP_VERSION\s*=\s*"([\d.]+)"', text or "", re.M)
    return tuple(int(x) for x in m.group(1).split(".")) if m else (0,)


def api_of(text):
    m = re.search(r"^LAUNCHER_API\s*=\s*(\d+)", text or "", re.M)
    return int(m.group(1)) if m else 1


def vstr(v):
    return ".".join(str(x) for x in v)


def fetch_remote_script(source):
    """Baixa o script de um link http(s) (raw do GitHub) ou lê de uma pasta local."""
    source = source.strip()
    name = "poe2_autopotion_gui.py"
    if source.lower().startswith("http"):
        req = urllib.request.Request(source.rstrip("/") + "/" + name,
                                     headers={"User-Agent": "PoE2AutoPotion", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.read().decode("utf-8")
    with open(os.path.join(source, name), "r", encoding="utf-8") as f:
        return f.read()


# ====================================================================== leitura de pixels
def life_mask(p):
    b, g, r = (p[..., i].astype(int) for i in range(3))
    return (r > 55) & (r > 2.2 * g) & (r > 2.2 * b) & (g < 70)


def mana_mask(p):
    b, g, r = (p[..., i].astype(int) for i in range(3))
    return (b > 90) & (b > 2.2 * r) & (b > 1.15 * g)


MASKS = {"life": life_mask, "mana": mana_mask}


def fill_rows(pixels, kind):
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


# ====================================================================== visibilidade do HUD do jogo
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


# ====================================================================== Windows (teclado / janelas)
PUL = ctypes.POINTER(ctypes.c_ulong)


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", PUL)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", PUL)]


class _I(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("i", _I)]


def setup_winapi():
    """Tipos de retorno corretos para handles (HWND) nas chamadas usadas."""
    try:
        u = ctypes.windll.user32
        u.GetForegroundWindow.restype = wintypes.HWND
        u.WindowFromPoint.restype = wintypes.HWND
        u.GetAncestor.restype = wintypes.HWND
        u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetParent.restype = wintypes.HWND
    except Exception:
        pass


def tap_key(key):
    sc = SCANCODES[key]
    user32 = ctypes.windll.user32
    for flags in (0x0008, 0x0008 | 0x0002):  # SCANCODE ; SCANCODE|KEYUP
        inp = INPUT(type=1, i=_I(ki=KEYBDINPUT(0, sc, flags, 0, None)))
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        time.sleep(0.015)


def find_game_hwnd(title):
    user32 = ctypes.windll.user32
    found = [0]

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not found[0] and user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value == title:
                    found[0] = hwnd
        return True

    user32.EnumWindows(cb, 0)
    return found[0]


def window_center(hwnd):
    r = wintypes.RECT()
    if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return (r.left + r.right) // 2, (r.top + r.bottom) // 2


def game_geometry(hwnd):
    """Posição da área cliente, altura da barra de título e escala de DPI da janela do jogo."""
    u = ctypes.windll.user32
    if not hwnd or not u.IsWindow(hwnd) or u.IsIconic(hwnd):
        return None
    cr, pt = wintypes.RECT(), wintypes.POINT(0, 0)
    if not u.GetClientRect(hwnd, ctypes.byref(cr)) or not u.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    try:
        dpi = u.GetDpiForWindow(hwnd) or 96
    except Exception:
        dpi = 96
    try:
        cap = u.GetSystemMetricsForDpi(4, dpi)  # SM_CYCAPTION
    except Exception:
        cap = u.GetSystemMetrics(4)
    style = u.GetWindowLongW(hwnd, -16)  # GWL_STYLE
    return {"cx": pt.x, "cy": pt.y, "cw": cr.right - cr.left, "ch": cr.bottom - cr.top,
            "scale": dpi / 96.0, "cap": cap or 23, "caption": (style & 0xC00000) == 0xC00000}


def key_down(vk):
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


def enable_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def trim_memory():
    """Devolve ao Windows a memória que não está em uso (reduz o 'working set')."""
    try:
        gc.collect()
        h = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.psapi.EmptyWorkingSet(h)
    except Exception:
        pass


def make_click_through(win):
    """Janela que não rouba clique nem foco (HUD e avisos sobre o jogo)."""
    try:
        u = ctypes.windll.user32
        wid = win.winfo_id()
        h = u.GetParent(wid) or wid
        ex = u.GetWindowLongW(h, -20)
        u.SetWindowLongW(h, -20, ex | 0x80000 | 0x20 | 0x80 | 0x08000000)
    except Exception:
        pass


# ====================================================================== bandeja do sistema (só ctypes)
class WinTray:
    """Ícone na bandeja sem bibliotecas externas (Shell_NotifyIconW + janela oculta numa thread)."""
    WM_CB = 0x0401

    def __init__(self, on_cmd, is_armed):
        self.on_cmd, self.is_armed = on_cmd, is_armed
        self.hwnd = None
        self.hicon = None
        self.ready = threading.Event()
        self.ok = False
        self.thread = None
        self.tip = "Auto Potion PoE2"
        self.taskbar_msg = 0

    # --- estruturas / API (criadas sob demanda: só existem no Windows)
    def _api(self):
        u, sh, gd, k = ctypes.windll.user32, ctypes.windll.shell32, ctypes.windll.gdi32, ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t
        self.WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", self.WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        class GUID(ctypes.Structure):
            _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

        class NID(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint32), ("hWnd", wintypes.HWND), ("uID", ctypes.c_uint32),
                        ("uFlags", ctypes.c_uint32), ("uCallbackMessage", ctypes.c_uint32), ("hIcon", wintypes.HICON),
                        ("szTip", ctypes.c_wchar * 128), ("dwState", ctypes.c_uint32), ("dwStateMask", ctypes.c_uint32),
                        ("szInfo", ctypes.c_wchar * 256), ("uTimeout", ctypes.c_uint32),
                        ("szInfoTitle", ctypes.c_wchar * 64), ("dwInfoFlags", ctypes.c_uint32), ("guidItem", GUID),
                        ("hBalloonIcon", wintypes.HICON)]

        class ICONINFO(ctypes.Structure):
            _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD), ("yHotspot", wintypes.DWORD),
                        ("hbmMask", wintypes.HBITMAP), ("hbmColor", wintypes.HBITMAP)]

        self.WNDCLASSW, self.NID, self.ICONINFO = WNDCLASSW, NID, ICONINFO
        W = wintypes
        u.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        u.RegisterClassW.restype = W.ATOM
        u.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID]
        u.CreateWindowExW.restype = W.HWND
        u.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
        u.GetMessageW.restype = ctypes.c_int
        u.TranslateMessage.argtypes = [ctypes.POINTER(W.MSG)]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
        u.DispatchMessageW.restype = LRESULT
        u.DestroyWindow.argtypes = [W.HWND]
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u.CreatePopupMenu.restype = W.HMENU
        u.AppendMenuW.argtypes = [W.HMENU, W.UINT, ctypes.c_size_t, W.LPCWSTR]
        u.TrackPopupMenu.argtypes = [W.HMENU, W.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.HWND, ctypes.c_void_p]
        u.TrackPopupMenu.restype = ctypes.c_int
        u.DestroyMenu.argtypes = [W.HMENU]
        u.GetCursorPos.argtypes = [ctypes.POINTER(W.POINT)]
        u.SetForegroundWindow.argtypes = [W.HWND]
        u.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
        u.CreateIconIndirect.restype = W.HICON
        u.DestroyIcon.argtypes = [W.HICON]
        sh.Shell_NotifyIconW.argtypes = [W.DWORD, ctypes.POINTER(NID)]
        sh.Shell_NotifyIconW.restype = W.BOOL
        gd.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, W.UINT, W.UINT, ctypes.c_void_p]
        gd.CreateBitmap.restype = W.HBITMAP
        gd.DeleteObject.argtypes = [W.HGDIOBJ]
        k.GetModuleHandleW.argtypes = [W.LPCWSTR]
        k.GetModuleHandleW.restype = W.HINSTANCE
        return u, sh, gd, k

    def _icon(self, armed):
        """Bolinha verde (ligado) ou cinza (desligado) 32x32 com borda branca."""
        u, sh, gd, k = self.api
        size, c, R = 32, 15.5, 14.0
        col = (67, 160, 71) if armed else (158, 158, 158)
        pix = bytearray(size * size * 4)
        for y in range(size):
            for x in range(size):
                d = ((x - c) ** 2 + (y - c) ** 2) ** 0.5
                i = (y * size + x) * 4
                if d <= R - 2.5:
                    pix[i:i + 4] = bytes((col[2], col[1], col[0], 255))
                elif d <= R:
                    pix[i:i + 4] = b"\xff\xff\xff\xff"
        buf = (ctypes.c_ubyte * len(pix)).from_buffer(pix)
        color = gd.CreateBitmap(size, size, 1, 32, buf)
        mask = gd.CreateBitmap(size, size, 1, 1, None)
        info = self.ICONINFO(True, 0, 0, mask, color)
        h = u.CreateIconIndirect(ctypes.byref(info))
        gd.DeleteObject(color)
        gd.DeleteObject(mask)
        return h

    def _nid(self):
        nid = self.NID()
        nid.cbSize = ctypes.sizeof(self.NID)
        nid.hWnd, nid.uID, nid.uFlags = self.hwnd, 1, 0x7  # MESSAGE | ICON | TIP
        nid.uCallbackMessage, nid.hIcon, nid.szTip = self.WM_CB, self.hicon, self.tip[:127]
        return nid

    def _notify(self, op):
        return self.api[1].Shell_NotifyIconW(op, ctypes.byref(self._nid()))

    def _menu(self, hwnd):
        u = self.api[0]
        m = u.CreatePopupMenu()
        u.AppendMenuW(m, 0, 1, "Abrir")
        u.AppendMenuW(m, 0, 2, "Desligar bot" if self.is_armed() else "Ligar bot")
        u.AppendMenuW(m, 0x800, 0, None)  # separador
        u.AppendMenuW(m, 0, 3, "Sair")
        pt = wintypes.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        u.SetForegroundWindow(hwnd)
        cmd = u.TrackPopupMenu(m, 0x0100 | 0x0002 | 0x0020, pt.x, pt.y, 0, hwnd, None)  # RETURNCMD|RIGHTBUTTON|BOTTOMALIGN
        u.PostMessageW(hwnd, 0, 0, 0)
        u.DestroyMenu(m)
        if cmd in (1, 2, 3):
            self.on_cmd({1: "open", 2: "toggle", 3: "quit"}[cmd])

    def _proc(self, hwnd, msg, wparam, lparam):
        u = self.api[0]
        try:
            if msg == self.WM_CB:
                ev = lparam & 0xFFFF
                if ev in (0x0202, 0x0203):      # clique / duplo clique esquerdo
                    self.on_cmd("open")
                elif ev in (0x0205, 0x007B):    # botão direito / menu de contexto
                    self._menu(hwnd)
                return 0
            if self.taskbar_msg and msg == self.taskbar_msg:  # explorer reiniciou: recoloca o ícone
                self._notify(0)
                return 0
            if msg == 0x0010:                   # WM_CLOSE
                u.DestroyWindow(hwnd)
                return 0
            if msg == 0x0002:                   # WM_DESTROY
                self._notify(2)
                u.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return u.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _run(self):
        try:
            self.api = u, sh, gd, k = self._api()
            self._wndproc = self.WNDPROC(self._proc)
            hinst = k.GetModuleHandleW(None)
            wc = self.WNDCLASSW()
            wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = self._wndproc, hinst, "PoE2AutoPotionTray"
            u.RegisterClassW(ctypes.byref(wc))
            self.hwnd = u.CreateWindowExW(0, "PoE2AutoPotionTray", "PoE2AP", 0, 0, 0, 0, 0, None, None, hinst, None)
            self.taskbar_msg = u.RegisterWindowMessageW("TaskbarCreated")
            self.hicon = self._icon(self.is_armed())
            self.ok = bool(self.hwnd) and bool(self._notify(0))  # NIM_ADD
            self.ready.set()
            if not self.ok:
                return
            msg = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            self.ok = False
        finally:
            self.ready.set()

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.ready.wait(3)
        return self.ok

    def set_armed(self, armed):
        if not self.ok:
            return
        try:
            old = self.hicon
            self.hicon = self._icon(armed)
            self.tip = f"Auto Potion PoE2 - {'LIGADO' if armed else 'desligado'}"
            self._notify(1)  # NIM_MODIFY
            if old:
                self.api[0].DestroyIcon(old)
        except Exception:
            pass

    def stop(self):
        try:
            if self.ok and self.hwnd:
                self.api[0].PostMessageW(self.hwnd, 0x0010, 0, 0)
                if self.thread:
                    self.thread.join(1.0)
            if self.hicon:
                self.api[0].DestroyIcon(self.hicon)
        except Exception:
            pass
        self.ok = False


# ====================================================================== bot (thread de fundo)
class Bot(threading.Thread):
    def __init__(self, cfg):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.armed = False
        self.stop_ev = threading.Event()
        self.req_adjust = threading.Event()   # ajuste manual (botão)
        self.force_adjust = False             # primeira execução / config migrada: ajusta sozinho
        self.logq = queue.Queue()
        self.counts = {"life": 0, "mana": 0}
        self.state = {"life": 0.0, "mana": 0.0, "focused": False, "dead": False, "bad_for": 0.0,
                      "monitor": 1, "game_found": False, "hud_ok": True, "rect": None}
        self.hwnd = 0
        self.cfg_changed = False
        self.templates = {}
        self.profile_key = None    # resolução (LxA) cuja calibração está em uso
        self.pending_key = None
        self.pending_since = 0.0
        self.want_profile = False  # falta gerar as imagens de calibração desta resolução
        self.profile_dirty = False
        self.refine = False        # calibrou com orbe não cheio: refina quando os orbes estiverem cheios
        self.need_display = True   # a interface/HUD precisa das leituras mesmo sem o bot agir
        self.idle_ms = 150
        self.toast = None          # aviso na tela: {"kind": run|done|fail, "text": ..., "until": ts}
        self.backup = None
        self.verify_at = 0.0

    def log(self, msg):
        self.logq.put(f"{time.strftime('%H:%M:%S')}  {msg}")

    def set_toast(self, kind, text, secs):
        self.toast = {"kind": kind, "text": text, "until": time.time() + secs}

    def pick_monitor(self, sct):
        sel = self.cfg["monitor"]
        mons = sct.monitors
        if sel == "auto":
            c = window_center(self.hwnd) if self.hwnd else None
            if c:
                for i, m in enumerate(mons[1:], 1):
                    if m["left"] <= c[0] < m["left"] + m["width"] and m["top"] <= c[1] < m["top"] + m["height"]:
                        return i
            sel = self.cfg["fallback_monitor"]
        try:
            sel = int(sel)
        except (ValueError, TypeError):
            sel = 1
        return sel if 1 <= sel < len(mons) else 1

    # ------------------------------------------------------------ ajuste automático do reconhecimento
    def same_geometry(self, found, W, H):
        for kind in ("life", "mana"):
            X1, Y1, X2, Y2 = box_in_frame(self.cfg[kind]["roi"], kind, W, H, self.cfg["ref_h"])
            f = found[kind]["roi"]
            if abs((X1 + X2) / 2.0 - (f[0] + f[2]) / 2.0) > 0.02 * H or abs(Y2 - f[3]) > 0.02 * H:
                return False
        return True

    @staticmethod
    def stable(samples, H):
        for kind in ("life", "mana"):
            cx = [s[0][kind]["cx"] for s in samples]
            bt = [s[0][kind]["bottom"] for s in samples]
            if max(cx) - min(cx) > 0.02 * H or max(bt) - min(bt) > 0.02 * H:
                return False
        return True

    def switch_profile(self, key):
        """Resolução (ou tamanho da janela) mudou: carrega a calibração já salva para ela, se existir."""
        prof = load_profile(key)
        c = self.cfg
        if prof:
            c["ref_h"] = prof["ref_h"]
            for kind in ("life", "mana"):
                c[kind].update({k: prof[kind][k] for k in ("roi", "patch", "full_rows")})
            self.templates = load_templates(key)
            self.cfg_changed = True
            self.force_adjust = False
            self.want_profile = False
            self.log(f"Calibração salva para {key} carregada.")
        else:
            self.want_profile = True
            if self.profile_key is not None:
                self.log(f"Resolução nova ({key}): usando a calibração escalada; se não reconhecer, ajusto sozinho.")
        self.profile_key = key

    def make_profile(self, sct, rect):
        """Reconhecimento já funciona nesta resolução: gera a pasta de calibração (imagens + perfil)."""
        self.want_profile = False
        left, top, W, H = rect
        key = f"{W}x{H}"
        frame = grab_rect(sct, rect)
        found = detect_both(frame)
        tpl = capture_templates(frame, self.cfg, key)   # imagens do HUD desta resolução (o HUD já foi validado)
        if tpl:
            self.templates = tpl
        save_profile(self.cfg, key, frame, found)
        self.log(f"Imagens de calibração de {key} geradas em calibracao\\{key}.")

    def apply_geometry(self, found, frame):
        H, W = frame.shape[:2]
        key = f"{W}x{H}"
        c = self.cfg
        self.backup = {"ref_h": c["ref_h"], "life": copy.deepcopy(c["life"]), "mana": copy.deepcopy(c["mana"]),
                       "templates": self.templates}
        c["ref_h"], c["roi_mode"] = H, "client"
        for kind, r in found.items():
            sx = W if kind == "mana" else 0
            x1, y1, x2, y2 = r["roi"]
            c[kind]["roi"] = [x1 - sx, y1 - H, x2 - sx, y2 - H]
            px1, py1, px2, py2 = r["patch"]
            c[kind]["patch"] = [px1 - sx, py1 - H, px2 - sx, py2 - H]
            c[kind]["full_rows"] = r["full_rows"]
        tpl = capture_templates(frame, c, key)
        if tpl:
            self.templates = tpl
        save_profile(c, key, frame, found)
        self.profile_key, self.want_profile = key, False
        self.cfg_changed = True
        self.verify_at = time.time() + 12

    def run_adjust(self, sct, rect, mode):
        """mode: 'manual' (botão), 'first' (primeira execução/migração) ou 'probe' (reconhecimento falhou).
        Retorna True se ajustou."""
        left, top, W, H = rect
        notify = mode != "probe"
        frame = grab_rect(sct, rect)
        first = detect_both(frame)
        if first is None:
            if notify:
                self.set_toast("fail", "Não encontrei os orbes de vida e mana.\n"
                                       "Deixe a tela do personagem visível (sem janelas abertas por cima).", 7)
                self.log("Ajuste: orbes não encontrados.")
            return False
        if mode == "probe" and self.same_geometry(first, W, H):
            return False  # a geometria está certa: a falha é outra coisa (janela por cima etc.)
        self.set_toast("run", "Ajustando o reconhecimento da tela do jogo...\nAguarde alguns segundos.", 30)
        self.log(f"Ajustando o reconhecimento da tela ({W}x{H})... aguarde.")
        samples = [(first, frame)]
        for _ in range(3):
            time.sleep(0.4)
            f2 = grab_rect(sct, rect)
            r2 = detect_both(f2)
            if r2 is None:
                break
            samples.append((r2, f2))
        if len(samples) < 3 or not self.stable(samples, H):
            self.set_toast("fail", "Não consegui estabilizar o reconhecimento.\n"
                                   "Deixe o personagem parado, sem janelas abertas, e tente de novo.", 7)
            self.log("Ajuste: leitura instável; vou tentar de novo se necessário.")
            return False
        self.apply_geometry(samples[-1][0], samples[-1][1])
        got = samples[-1][0]
        self.refine = not (got["life"]["exact"] and got["mana"]["exact"])
        if self.refine:
            self.log("Dica: com vida e mana cheias o ajuste fica ainda mais preciso (refino automático).")
        self.set_toast("done", "Ajuste concluído! Reconhecimento da tela pronto.", 4)
        self.log(f"Ajuste concluído para {W}x{H}: orbes e HUD reconhecidos.")
        return True

    def run(self):
        below = {"life": 0, "mana": 0}
        last_use = {"life": 0.0, "mana": 0.0}
        last_hwnd = last_pick = last_rect_t = last_adj = last_probe = 0.0
        probe_gap = 5.0
        rect = None
        mon_idx = 1
        fail_since = None
        hud_streak = 0
        hud_prev = True
        adj_attempts = 0
        last_prof_save = last_refine = 0.0
        err_logged = False
        with mss.mss() as sct:
            while not self.stop_ev.is_set():
                try:
                    cfg = self.cfg
                    t = time.time()
                    if t - last_hwnd > 1.5:
                        self.hwnd = find_game_hwnd(cfg["window_title"])
                        self.state["game_found"] = bool(self.hwnd)
                        last_hwnd = t

                    fg = ctypes.windll.user32.GetForegroundWindow()
                    focused = (not cfg["require_focus"]) or (bool(self.hwnd) and fg == self.hwnd)
                    self.state["focused"] = focused

                    # economia: só captura a tela se o bot vai agir ou se a interface/HUD precisa dos valores
                    if not ((self.armed and focused) or self.need_display or self.req_adjust.is_set()
                            or self.force_adjust):
                        below["life"] = below["mana"] = 0
                        time.sleep(0.15)
                        continue

                    if t - last_pick > 1.5:
                        mon_idx = self.pick_monitor(sct)
                        self.state["monitor"] = mon_idx
                        last_pick = t
                    mon = sct.monitors[mon_idx]
                    if rect is None or t - last_rect_t > 0.25:
                        rect = client_rect(self.hwnd, mon)
                        last_rect_t = t
                        self.state["rect"] = rect
                    left, top, W, H = rect

                    # resolução/tamanho da janela mudou? carrega a calibração dessa resolução (se já existir)
                    key = f"{W}x{H}"
                    if key != self.profile_key:
                        if self.pending_key != key:
                            self.pending_key, self.pending_since = key, t
                        if self.profile_key is None or t - self.pending_since >= 1.5:
                            self.switch_profile(key)
                            self.pending_key = None
                    else:
                        self.pending_key = None

                    # ajuste pedido pelo usuário, ou automático na 1ª execução / config antiga
                    if self.req_adjust.is_set():
                        self.req_adjust.clear()
                        self.force_adjust = False
                        self.run_adjust(sct, rect, "manual")
                        rect = None
                        continue
                    if self.force_adjust and self.state["game_found"] and t - last_adj >= 6:
                        last_adj, adj_attempts = t, adj_attempts + 1
                        ok = self.run_adjust(sct, rect, "first")
                        if ok or adj_attempts >= 8:
                            self.force_adjust = False
                            if not ok:
                                self.log("Desisti do ajuste automático inicial; use Calibração > Ajustar.")
                        rect = None
                        continue

                    # leitura dos orbes (recortes relativos à área do jogo)
                    pct = {}
                    for kind in ("life", "mana"):
                        X1, Y1, X2, Y2 = box_in_frame(cfg[kind]["roi"], kind, W, H, cfg["ref_h"])
                        rows = fill_rows(grab_rect(sct, (left + X1, top + Y1, X2 - X1, Y2 - Y1)), kind)
                        s = H / float(cfg["ref_h"])
                        full = max(1.0, cfg[kind]["full_rows"] * s)
                        if rows > full * 1.03 and hud_prev:  # aprende a altura real do orbe cheio
                            cfg[kind]["full_rows"] = int(rows / s)
                            self.cfg_changed = self.profile_dirty = True
                            full = rows
                        pct[kind] = min(100.0, rows / full * 100.0)

                    # os orbes estão visíveis? (compara trechos fixos do HUD com o modelo gravado)
                    if cfg.get("hud_check", True):
                        if not self.templates and pct["life"] > 1.0 and pct["mana"] > 1.0:
                            self.templates = capture_templates(grab_rect(sct, rect), cfg, self.profile_key or key)
                            if self.templates:
                                self.log("Modelo do HUD gravado automaticamente.")
                        seen = bool(self.templates)
                        if seen:
                            for kind in ("life", "mana"):
                                X1, Y1, X2, Y2 = box_in_frame(cfg[kind]["patch"], kind, W, H, cfg["ref_h"])
                                v = patch_vec(grab_rect(sct, (left + X1, top + Y1, X2 - X1, Y2 - Y1)))
                                if v is None or corr(v, self.templates[kind]) < cfg.get("hud_corr_min", 0.6):
                                    seen = False
                                    break
                        hud_streak = hud_streak + 1 if seen else 0
                        hud_ok = hud_streak >= 3
                    else:
                        hud_streak, hud_ok = 3, True
                    if focused and hud_ok != hud_prev:
                        self.log("HUD visível - poções liberadas" if hud_ok else "HUD oculto (janela aberta?) - poções pausadas")
                    if focused:
                        hud_prev = hud_ok
                    dead = hud_ok and pct["life"] <= 1.0 and pct["mana"] > 1.0

                    # reconhecimento falhando? tenta achar os orbes em outro lugar e se ajusta sozinho
                    bad = (not hud_ok) or (pct["life"] <= 1.0 and pct["mana"] <= 1.0)
                    if bad:
                        fail_since = fail_since or t
                        if t - fail_since >= 3 and t - last_probe >= probe_gap:
                            last_probe = t
                            probe_gap = min(30.0, probe_gap * 1.5)
                            if self.run_adjust(sct, rect, "probe"):
                                probe_gap, fail_since, rect = 5.0, None, None
                                continue
                    else:
                        fail_since, probe_gap = None, 5.0
                    if self.refine and hud_ok and t - last_refine > 10:   # refino quando os orbes estiverem cheios
                        last_refine = t
                        fr = grab_rect(sct, rect)
                        r = detect_both(fr)
                        if r and r["life"]["exact"] and r["mana"]["exact"]:
                            self.refine = False
                            if not self.same_geometry(r, W, H) and self.run_adjust(sct, rect, "probe"):
                                rect = None
                                continue
                    if self.want_profile and hud_ok and pct["life"] > 1.0 and pct["mana"] > 1.0:
                        self.make_profile(sct, rect)
                    if self.profile_dirty and t - last_prof_save > 30:
                        self.profile_dirty, last_prof_save = False, t
                        save_profile(cfg, self.profile_key or key)
                    if self.verify_at and t >= self.verify_at:   # o ajuste recente não resolveu? desfaz
                        self.verify_at = 0.0
                        # só desfaz se os orbes seguem lendo 0% com o HUD visível (não por causa de janela aberta)
                        if hud_ok and pct["life"] <= 1.0 and pct["mana"] <= 1.0 and self.backup:
                            b = self.backup
                            cfg["ref_h"] = b["ref_h"]
                            cfg["life"].update(b["life"])
                            cfg["mana"].update(b["mana"])
                            self.templates = b["templates"]
                            self.cfg_changed = True
                            save_profile(cfg, self.profile_key or key)
                            self.log("O ajuste não melhorou a leitura; voltei à calibração anterior.")
                    self.state.update(life=pct["life"], mana=pct["mana"], dead=dead, hud_ok=hud_ok,
                                      bad_for=(t - fail_since) if fail_since else 0.0)

                    # nunca usa poção se não reconhece os orbes (os dois lendo 0%): evita apertar teclas à toa
                    recognized = not (pct["life"] <= 1.0 and pct["mana"] <= 1.0)
                    for kind in ("life", "mana"):
                        c = cfg[kind]
                        if not (self.armed and focused and hud_ok and recognized and not dead) or pct[kind] >= c["threshold"]:
                            below[kind] = 0
                            continue
                        below[kind] += 1
                        if below[kind] >= cfg["confirm_reads"] and t - last_use[kind] >= c["cooldown"]:
                            tap_key(c["key"])
                            last_use[kind] = time.time()
                            self.counts[kind] += 1
                            self.log(f"{'Vida' if kind == 'life' else 'Mana'} {pct[kind]:.0f}% < {c['threshold']}% -> tecla {c['key']}")
                    err_logged = False
                    active = self.armed and focused
                    time.sleep((cfg["poll_ms"] if active else max(self.idle_ms, 50)) / 1000.0)
                except Exception as e:  # não derruba o bot por um erro de captura
                    rect = None
                    if not err_logged:
                        self.log(f"Erro na leitura: {e}")
                        err_logged = True
                    time.sleep(0.5)


# ====================================================================== HUD sobre a barra de título do jogo
class Overlay:
    BG = "#1b1b1b"

    def __init__(self, app):
        self.app = app
        self.win = None
        self.geo = ""
        self.shown = False
        self.alpha = None
        self.font = None

    def ensure(self):
        if self.win is not None:
            return
        w = tk.Toplevel(self.app.root)
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg=self.BG)
        self.dot = tk.Label(w, text="\u25CF", bg=self.BG, fg="#9e9e9e", font=("Segoe UI", 10))
        self.dot.pack(side="left", padx=(6, 2))
        self.txt = tk.Label(w, text="", bg=self.BG, fg="#eeeeee", font=("Segoe UI", 9), anchor="w")
        self.txt.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.font = tkfont.Font(font=self.txt.cget("font")) if tkfont else None
        w.update_idletasks()
        make_click_through(w)
        self.win = w

    def hide(self):
        if self.win is not None and self.shown:
            self.win.withdraw()
            self.shown = False

    def destroy(self):
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
        self.win, self.shown = None, False

    def game_visible(self, g):
        """O jogo está à frente (foco) ou a barra de título dele não está coberta por outra janela?"""
        hwnd = self.app.bot.hwnd
        u = ctypes.windll.user32
        if u.GetForegroundWindow() == hwnd:
            return True
        s = g["scale"]
        if g["caption"]:
            y = g["cy"] - g["cap"] + g["cap"] // 2
            probes = [g["cx"] + int(60 * s), g["cx"] + g["cw"] - int(144 * s)]
        else:
            y = g["cy"] + 3
            probes = [g["cx"] + 20]
        for px in probes:
            h = u.WindowFromPoint(wintypes.POINT(px, y))
            if not h or u.GetAncestor(h, 2) != hwnd:  # GA_ROOT
                return False
        return True

    def fit(self, text, px):
        if self.font is None:  # sem tkinter.font: estimativa por caracteres
            n = max(8, int(px / 7))
            return text if len(text) <= n else text[:n - 1] + "\u2026"
        if self.font.measure(text) <= px:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.font.measure(text[:mid] + "\u2026") <= px:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo] + "\u2026"

    def update(self):
        cfg = self.app.cfg
        if not cfg.get("hud_overlay", True):
            self.hide()
            return
        g = game_geometry(self.app.bot.hwnd)
        if not g or not self.game_visible(g):
            self.hide()
            return
        s = g["scale"]
        if g["caption"]:  # modo janela: fica sobre a barra de título, entre o nome e os botões
            h, y = g["cap"], g["cy"] - g["cap"]
            x, avail = g["cx"] + int(130 * s), g["cw"] - int(280 * s)
        else:             # sem barra de título: faixa discreta no topo da janela
            h, y = int(22 * s), g["cy"]
            avail = min(g["cw"], int(700 * s))
            x = g["cx"] + (g["cw"] - avail) // 2
        if avail < int(160 * s):
            self.hide()
            return
        w = min(avail, int(720 * s))
        self.ensure()
        geo = f"{w}x{h}+{x}+{y}"
        if geo != self.geo:
            self.win.geometry(geo)
            self.geo = geo
        alpha = max(40, min(100, int(cfg.get("hud_alpha", 92))))
        if alpha != self.alpha:
            self.win.attributes("-alpha", alpha / 100.0)
            self.alpha = alpha
        _long, short, color = self.app.status_info()
        st = self.app.bot.state
        text = f"{short} | HP {st['life']:.0f}%  MP {st['mana']:.0f}%"
        if cfg.get("hud_show_log", True) and self.app.last_log:
            text += f" | {self.app.last_log}"
        self.dot.config(fg=color)
        self.txt.config(text=self.fit(text, w - 34))
        if not self.shown:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self.shown = True


class Toast:
    """Aviso grande no topo da área do jogo (ex.: 'Ajustando o reconhecimento... aguarde')."""
    COLORS = {"run": ("#ffb300", "#1b1b1b"), "done": ("#2e7d32", "#ffffff"), "fail": ("#c62828", "#ffffff")}

    def __init__(self, app):
        self.app = app
        self.win = None
        self.shown = False
        self.sig = None

    def ensure(self):
        if self.win is not None:
            return
        w = tk.Toplevel(self.app.root)
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        self.lbl = tk.Label(w, text="", font=("Segoe UI", 12, "bold"), padx=18, pady=10, justify="center")
        self.lbl.pack()
        w.update_idletasks()
        make_click_through(w)
        self.win = w

    def hide(self):
        if self.win is not None and self.shown:
            self.win.withdraw()
            self.shown = False

    def destroy(self):
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
        self.win, self.shown = None, False

    def update(self):
        tz = self.app.bot.toast
        if not tz or time.time() > tz["until"]:
            self.hide()
            return
        self.ensure()
        bg, fg = self.COLORS.get(tz["kind"], self.COLORS["run"])
        rect = self.app.bot.state.get("rect")
        sig = (tz["kind"], tz["text"], rect)
        if sig != self.sig:
            wrap = int((rect[2] if rect else self.app.root.winfo_screenwidth()) * 0.6)
            self.lbl.config(text=tz["text"], bg=bg, fg=fg, wraplength=max(300, wrap))
            self.win.configure(bg=bg)
            self.win.update_idletasks()
            w, h = self.lbl.winfo_reqwidth(), self.lbl.winfo_reqheight()
            if rect:
                x, y = rect[0] + (rect[2] - w) // 2, rect[1] + int(rect[3] * 0.06)
            else:
                x, y = (self.app.root.winfo_screenwidth() - w) // 2, 60
            self.win.geometry(f"+{max(0, x)}+{max(0, y)}")
            self.sig = sig
        if not self.shown:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self.shown = True


# ====================================================================== interface
MENUS = [("pocoes", "Poções"), ("auto", "Automação"), ("perf", "Desempenho"), ("hud", "HUD e janelas"),
         ("calib", "Calibração"), ("log", "Log"), ("sys", "Sistema / atualização")]


class App:
    def __init__(self, root):
        self.root = root
        self.cfg, needs_adjust = load_cfg()
        first_run = not os.path.exists(CFG_PATH)
        self.bot = Bot(self.cfg)
        self.bot.force_adjust = first_run or needs_adjust
        self.overlay = Overlay(self)
        self.toast = Toast(self)
        self.loading = True
        self.dirty = False
        self.prev_toggle = False
        self.tick = 0
        self.v = {}
        self.floats = {}
        self.preview_img = None
        self.log_lines = deque(maxlen=300)
        self.last_log = ""
        self.logbox = None
        self.tray = None
        self.in_tray = False
        self.tray_q = queue.Queue()
        self.upd_q = queue.Queue()
        self.last_trim = time.time()

        root.title(f"Auto Potion PoE2 v{APP_VERSION}")
        root.resizable(False, False)
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        self.make_vars()
        self.build_main()
        self.load_vars()
        self.loading = False
        self.bot.start()
        if self.bot.force_adjust:
            self.bot.log("Reconhecimento da tela será ajustado automaticamente quando o jogo estiver visível.")
        if self.cfg.get("auto_start"):
            self.set_armed(True)
        root.bind("<Unmap>", self.on_unmap)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(60, self.on_tick)

    # ---------------------------------------------------------------- variáveis
    def make_vars(self):
        v = self.v
        for kind in ("life", "mana"):
            v[f"{kind}_thr"] = tk.IntVar()
            v[f"{kind}_key"] = tk.StringVar()
            v[f"{kind}_cd"] = tk.StringVar()
        for name in ("focus", "hud", "auto_start", "topmost", "ov", "ovlog", "float", "tray", "upd_auto"):
            v[name] = tk.BooleanVar()
        for name in ("monitor", "toggle", "poll", "idle", "confirm", "upd_src"):
            v[name] = tk.StringVar()
        v["alpha"] = tk.IntVar()

    def load_vars(self):
        c, v = self.cfg, self.v
        self.loading = True
        for kind in ("life", "mana"):
            v[f"{kind}_thr"].set(c[kind]["threshold"])
            v[f"{kind}_key"].set(c[kind]["key"])
            v[f"{kind}_cd"].set(str(c[kind]["cooldown"]))
        v["focus"].set(c["require_focus"])
        v["hud"].set(c.get("hud_check", True))
        v["auto_start"].set(c["auto_start"])
        v["topmost"].set(c["topmost"])
        v["ov"].set(c.get("hud_overlay", True))
        v["ovlog"].set(c.get("hud_show_log", True))
        v["float"].set(c.get("float_topmost", True))
        v["tray"].set(c.get("min_to_tray", True))
        v["alpha"].set(c.get("hud_alpha", 92))
        v["monitor"].set("Automático (onde o jogo está)" if c["monitor"] == "auto" else str(c["monitor"]))
        v["toggle"].set(c["toggle_key"])
        v["poll"].set(str(c["poll_ms"]))
        v["idle"].set(str(c["idle_poll_ms"]))
        v["confirm"].set(str(c["confirm_reads"]))
        u = load_update_cfg()
        v["upd_auto"].set(bool(u.get("auto_update", True)))
        v["upd_src"].set(u.get("update_source", ""))
        self.root.attributes("-topmost", bool(c["topmost"]))
        self.loading = False

    def sync(self, *_):
        if self.loading:
            return
        c, v = self.cfg, self.v
        try:
            for kind in ("life", "mana"):
                c[kind]["threshold"] = int(v[f"{kind}_thr"].get())
                c[kind]["key"] = v[f"{kind}_key"].get() or c[kind]["key"]
                c[kind]["cooldown"] = max(0.1, float(v[f"{kind}_cd"].get().replace(",", ".")))
            c["require_focus"] = bool(v["focus"].get())
            c["hud_check"] = bool(v["hud"].get())
            c["auto_start"] = bool(v["auto_start"].get())
            c["topmost"] = bool(v["topmost"].get())
            c["hud_overlay"] = bool(v["ov"].get())
            c["hud_show_log"] = bool(v["ovlog"].get())
            c["float_topmost"] = bool(v["float"].get())
            c["min_to_tray"] = bool(v["tray"].get())
            c["hud_alpha"] = int(v["alpha"].get())
            m = v["monitor"].get()
            c["monitor"] = "auto" if m.startswith("Auto") else int(m)
            c["toggle_key"] = v["toggle"].get() if v["toggle"].get() in FKEYS else "F8"
            c["poll_ms"] = max(5, int(float(v["poll"].get())))
            c["idle_poll_ms"] = max(50, int(float(v["idle"].get())))
            c["confirm_reads"] = max(1, int(float(v["confirm"].get())))
        except (ValueError, tk.TclError):
            return
        self.root.attributes("-topmost", c["topmost"])
        for w in self.floats.values():
            try:
                w.attributes("-topmost", bool(c["float_topmost"]))
            except tk.TclError:
                pass
        self.dirty = True

    # ---------------------------------------------------------------- janela principal
    def build_main(self):
        pad = {"padx": 8, "pady": 4}
        main = ttk.Frame(self.root, padding=8)
        main.grid()
        self.btn = tk.Button(main, text="LIGAR", font=("Segoe UI", 14, "bold"), width=22, height=2,
                             bg="#2e7d32", fg="white", activebackground="#388e3c", command=self.toggle)
        self.btn.grid(row=0, column=0, columnspan=2, **pad)
        self.status = ttk.Label(main, text="Desligado", font=("Segoe UI", 10, "bold"))
        self.status.grid(row=1, column=0, columnspan=2)

        meters = ttk.LabelFrame(main, text="Leitura em tempo real")
        meters.grid(row=2, column=0, columnspan=2, sticky="ew", **pad)
        self.meter = {}
        for r, (kind, name) in enumerate((("life", "Vida"), ("mana", "Mana"))):
            ttk.Label(meters, text=name, width=5).grid(row=r, column=0, **pad)
            cv = tk.Canvas(meters, width=240, height=20, bg="#222", highlightthickness=0)
            cv.grid(row=r, column=1, **pad)
            lbl = ttk.Label(meters, text="0%", width=5)
            lbl.grid(row=r, column=2, **pad)
            self.meter[kind] = (cv, lbl)
        self.counter = ttk.Label(meters, text="Poções usadas: vida 0 | mana 0")
        self.counter.grid(row=2, column=0, columnspan=3, pady=(0, 4))

        menus = ttk.LabelFrame(main, text="Menus (abrem em caixas flutuantes)")
        menus.grid(row=3, column=0, columnspan=2, sticky="ew", **pad)
        for i, (key, name) in enumerate(MENUS):
            ttk.Button(menus, text=name, width=20, command=lambda k=key: self.toggle_menu(k)).grid(
                row=i // 2, column=i % 2, padx=4, pady=3)
        ttk.Label(main, text="Minimizar = vai para a bandeja (menor consumo).", foreground="#666").grid(
            row=4, column=0, columnspan=2)

    # ---------------------------------------------------------------- menus flutuantes
    def toggle_menu(self, key):
        w = self.floats.get(key)
        if w is not None and w.winfo_exists():
            self.close_menu(key)
        else:
            self.open_menu(key)

    def open_menu(self, key):
        title = dict(MENUS)[key]
        w = tk.Toplevel(self.root)
        w.title(f"{title} - Auto Potion")
        w.resizable(False, False)
        if self.cfg.get("float_topmost", True):
            w.attributes("-topmost", True)
        frame = ttk.Frame(w, padding=10)
        frame.pack()
        getattr(self, f"menu_{key}")(frame)
        w.update_idletasks()
        pos = self.cfg["win_pos"].get(key)
        if pos:
            x = max(0, min(int(pos[0]), self.root.winfo_screenwidth() - 120))
            y = max(0, min(int(pos[1]), self.root.winfo_screenheight() - 80))
        else:
            n = sum(1 for k2, w2 in self.floats.items() if k2 != key and w2.winfo_exists())
            x = self.root.winfo_x() + self.root.winfo_width() + 12 + n * 26
            y = self.root.winfo_y() + n * 34
        w.geometry(f"+{x}+{y}")
        w.protocol("WM_DELETE_WINDOW", lambda k=key: self.close_menu(k))
        self.floats[key] = w

    def close_menu(self, key):
        w = self.floats.pop(key, None)
        if w is None:
            return
        try:
            self.cfg["win_pos"][key] = [w.winfo_x(), w.winfo_y()]
            self.dirty = True
            w.destroy()
        except tk.TclError:
            pass
        if key == "log":
            self.logbox = None

    def grid_pad(self, widget, row, col, **kw):
        widget.grid(row=row, column=col, padx=6, pady=4, **kw)

    def menu_pocoes(self, f):
        for c, t in enumerate(("", "Usar abaixo de (%)", "Tecla", "Intervalo (s)")):
            ttk.Label(f, text=t).grid(row=0, column=c)
        for r, (kind, name) in enumerate((("life", "Vida"), ("mana", "Mana")), 1):
            ttk.Label(f, text=name).grid(row=r, column=0, padx=6, pady=4)
            sc = tk.Scale(f, from_=1, to=99, orient="horizontal", length=170, variable=self.v[f"{kind}_thr"],
                          command=lambda _v: self.sync())
            self.grid_pad(sc, r, 1)
            cb = ttk.Combobox(f, width=3, state="readonly", values=list(SCANCODES), textvariable=self.v[f"{kind}_key"])
            self.grid_pad(cb, r, 2)
            cb.bind("<<ComboboxSelected>>", lambda _e: self.sync())
            sp = ttk.Spinbox(f, from_=0.2, to=5.0, increment=0.1, width=5, textvariable=self.v[f"{kind}_cd"],
                             command=self.sync)
            self.grid_pad(sp, r, 3)
            sp.bind("<KeyRelease>", lambda _e: self.sync())

    def menu_auto(self, f):
        for r, (key, text) in enumerate((
                ("focus", "Só agir com o PoE2 em foco (recomendado)"),
                ("hud", "Pausar se os orbes não estiverem visíveis (janelas abertas)"),
                ("auto_start", "Ligar o bot ao abrir o programa"),
                ("topmost", "Manter a janela principal sempre no topo"))):
            ttk.Checkbutton(f, text=text, variable=self.v[key], command=self.sync).grid(
                row=r, column=0, columnspan=2, sticky="w", padx=6, pady=3)
        ttk.Label(f, text="Monitor do jogo").grid(row=4, column=0, sticky="w", padx=6, pady=4)
        mcb = ttk.Combobox(f, width=26, state="readonly", textvariable=self.v["monitor"],
                           values=["Automático (onde o jogo está)", "1", "2", "3", "4"])
        mcb.grid(row=4, column=1, sticky="w", padx=6)
        mcb.bind("<<ComboboxSelected>>", lambda _e: self.sync())
        ttk.Label(f, text="Tecla liga/desliga").grid(row=5, column=0, sticky="w", padx=6, pady=4)
        tcb = ttk.Combobox(f, width=6, state="readonly", textvariable=self.v["toggle"], values=list(FKEYS))
        tcb.grid(row=5, column=1, sticky="w", padx=6)
        tcb.bind("<<ComboboxSelected>>", lambda _e: self.sync())

    def menu_perf(self, f):
        rows = (("Leitura com o jogo em foco (ms)", "poll", 5, 100, 5),
                ("Leitura em segundo plano (ms)", "idle", 50, 1000, 50),
                ("Confirmações antes de apertar", "confirm", 1, 5, 1))
        for r, (text, key, lo, hi, inc) in enumerate(rows):
            ttk.Label(f, text=text).grid(row=r, column=0, sticky="w", padx=6, pady=4)
            sp = ttk.Spinbox(f, from_=lo, to=hi, increment=inc, width=6, textvariable=self.v[key], command=self.sync)
            sp.grid(row=r, column=1, padx=6)
            sp.bind("<KeyRelease>", lambda _e: self.sync())
        ttk.Label(f, text="Dica: valores menores reagem mais rápido; maiores gastam menos CPU.\n"
                          "Fora do jogo e sem HUD/janelas abertas o programa nem captura a tela.",
                  foreground="#666").grid(row=3, column=0, columnspan=2, padx=6, pady=(6, 0), sticky="w")

    def menu_hud(self, f):
        for r, (key, text) in enumerate((
                ("ov", "Mostrar HUD sobre a barra de título do jogo (modo janela)"),
                ("ovlog", "Mostrar o último evento do log no HUD"),
                ("float", "Manter as caixas de menu sempre no topo"),
                ("tray", "Minimizar envia para a bandeja do sistema"))):
            ttk.Checkbutton(f, text=text, variable=self.v[key], command=self.sync).grid(
                row=r, column=0, columnspan=2, sticky="w", padx=6, pady=3)
        ttk.Label(f, text="Opacidade do HUD (%)").grid(row=4, column=0, sticky="w", padx=6, pady=4)
        tk.Scale(f, from_=40, to=100, orient="horizontal", length=160, variable=self.v["alpha"],
                 command=lambda _v: self.sync()).grid(row=4, column=1, padx=6)
        ttk.Label(f, text="Com caixas abertas, minimizar mantém a janela na barra de tarefas.",
                  foreground="#666").grid(row=5, column=0, columnspan=2, padx=6, pady=(6, 0), sticky="w")

    def menu_calib(self, f):
        ttk.Button(f, text="Ajustar reconhecimento automaticamente", width=38, command=self.detect).grid(
            row=0, column=0, padx=6, pady=4)
        ttk.Button(f, text="Pré-visualizar recortes", width=38, command=self.preview).grid(row=1, column=0, padx=6, pady=4)
        ttk.Button(f, text="Abrir pasta de calibração (imagens)", width=38, command=self.open_cal).grid(
            row=2, column=0, padx=6, pady=4)
        ttk.Button(f, text="Restaurar padrões", width=38, command=self.reset).grid(row=3, column=0, padx=6, pady=4)
        ttk.Label(f, text="Cada resolução ganha a sua própria calibração e imagens, geradas neste computador.\n"
                          "O programa se ajusta sozinho (janela, borderless ou tela cheia, qualquer escala\n"
                          "da interface). Para o melhor resultado: personagem parado, sem janelas abertas.",
                  foreground="#666").grid(row=4, column=0, padx=6, pady=(6, 0))

    def menu_log(self, f):
        box = tk.Text(f, height=14, width=70, state="disabled", bg="#1b1b1b", fg="#ddd", font=("Consolas", 9))
        sb = ttk.Scrollbar(f, command=box.yview)
        box.config(yscrollcommand=sb.set)
        box.grid(row=0, column=0)
        sb.grid(row=0, column=1, sticky="ns")
        ttk.Button(f, text="Limpar", command=self.clear_log).grid(row=1, column=0, sticky="e", pady=(6, 0))
        self.logbox = box
        box.config(state="normal")
        box.insert("end", "\n".join(self.log_lines) + ("\n" if self.log_lines else ""))
        box.see("end")
        box.config(state="disabled")

    def menu_sys(self, f):
        ttk.Label(f, text=f"Versão instalada: {APP_VERSION}", font=("Segoe UI", 10, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=6, pady=4)
        ttk.Button(f, text="Verificar atualizações agora", command=self.check_updates).grid(
            row=1, column=0, columnspan=2, sticky="w", padx=6, pady=4)
        ttk.Checkbutton(f, text="Verificar atualizações ao iniciar", variable=self.v["upd_auto"],
                        command=self.save_upd).grid(row=2, column=0, columnspan=2, sticky="w", padx=6, pady=3)
        ttk.Label(f, text="Fonte das atualizações\n(link raw do GitHub ou pasta)").grid(row=3, column=0, sticky="w", padx=6)
        e = ttk.Entry(f, width=48, textvariable=self.v["upd_src"])
        e.grid(row=3, column=1, padx=6, pady=4)
        e.bind("<FocusOut>", lambda _e: self.save_upd())
        e.bind("<Return>", lambda _e: self.save_upd())
        bt = ttk.Frame(f)
        bt.grid(row=4, column=0, columnspan=2, pady=(8, 0))
        ttk.Button(bt, text="Reiniciar programa", command=self.restart_app).grid(row=0, column=0, padx=4)
        ttk.Button(bt, text="Abrir pasta do programa", command=self.open_data).grid(row=0, column=1, padx=4)

    # ---------------------------------------------------------------- ações
    def set_armed(self, on):
        self.bot.armed = on
        if on:
            self.btn.config(text="DESLIGAR", bg="#c62828", activebackground="#d32f2f")
        else:
            self.btn.config(text="LIGAR", bg="#2e7d32", activebackground="#388e3c")
        self.bot.log("Bot LIGADO" if on else "Bot DESLIGADO")
        self.refresh_tray()

    def toggle(self):
        self.set_armed(not self.bot.armed)

    def detect(self):
        self.bot.log("Ajuste manual do reconhecimento da tela pedido.")
        self.bot.req_adjust.set()

    def reset(self):
        self.cfg.clear()
        self.cfg.update(copy.deepcopy(DEFAULT))
        if self.bot.profile_key:
            shutil.rmtree(profile_dir(self.bot.profile_key), ignore_errors=True)
        self.bot.templates = {}
        self.bot.profile_key = None
        self.load_vars()
        self.dirty = True
        self.bot.force_adjust = True
        self.bot.log("Padrões restaurados; o reconhecimento será ajustado automaticamente.")

    def clear_log(self):
        self.log_lines.clear()
        self.last_log = ""
        if self.logbox is not None:
            self.logbox.config(state="normal")
            self.logbox.delete("1.0", "end")
            self.logbox.config(state="disabled")

    def open_data(self):
        try:
            os.startfile(HOME)  # type: ignore[attr-defined]
        except Exception as e:
            self.bot.log(f"Não consegui abrir a pasta: {e}")

    def open_cal(self):
        d = profile_dir(self.bot.profile_key) if self.bot.profile_key else CAL_DIR
        if not os.path.isdir(d):
            d = CAL_DIR
        try:
            os.startfile(d)  # type: ignore[attr-defined]
        except Exception as e:
            self.bot.log(f"Não consegui abrir a pasta: {e}")

    def preview(self):
        try:
            with mss.mss() as s:
                idx = self.bot.state["monitor"]
                mon = s.monitors[idx if idx < len(s.monitors) else 1]
                left, top, W, H = client_rect(self.bot.hwnd, mon)
                y0 = int(H * 0.65)
                shot = s.grab({"left": left, "top": top + y0, "width": W, "height": H - y0})
                png = mss.tools.to_png(shot.rgb, shot.size)
            win = tk.Toplevel(self.root)
            win.title("Pré-visualização (ciano = vida, verde = mana, amarelo = trecho do HUD)")
            k = max(1, round(W / 960.0))
            img = tk.PhotoImage(data=base64.b64encode(png)).subsample(k, k)
            self.preview_img = img
            cv = tk.Canvas(win, width=img.width(), height=img.height(), highlightthickness=0)
            cv.pack()
            cv.create_image(0, 0, anchor="nw", image=img)
            for kind, color in (("life", "#00ffff"), ("mana", "#00ff00")):
                for key, col in (("roi", color), ("patch", "#ffeb3b")):
                    x1, y1, x2, y2 = box_in_frame(self.cfg[kind][key], kind, W, H, self.cfg["ref_h"])
                    cv.create_rectangle(x1 / k, (y1 - y0) / k, x2 / k, (y2 - y0) / k, outline=col, width=2)
        except Exception as e:
            self.bot.log(f"Erro na pré-visualização: {e}")

    # ---------------------------------------------------------------- atualização (com confirmação)
    def save_upd(self):
        if self.loading:
            return
        u = load_update_cfg()
        u["auto_update"] = bool(self.v["upd_auto"].get())
        u["update_source"] = self.v["upd_src"].get().strip()
        save_update_cfg(u)

    def check_updates(self):
        src = (self.v["upd_src"].get() or load_update_cfg().get("update_source", "")).strip()
        if not src:
            messagebox.showinfo("Atualização", "Preencha a fonte das atualizações (link raw do GitHub ou pasta).")
            return
        self.save_upd()
        self.bot.log("Procurando atualizações...")

        def worker():
            try:
                self.upd_q.put(("ok", fetch_remote_script(src)))
            except Exception as e:
                self.upd_q.put(("err", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def handle_update_result(self, kind, payload):
        if kind == "err":
            self.bot.log(f"Falha ao procurar atualização: {payload}")
            messagebox.showwarning("Atualização", f"Não consegui verificar atualizações:\n{payload}")
            return
        with open(SELF_PATH, "r", encoding="utf-8") as f:
            cur = version_of(f.read())
        remote, new = payload, version_of(payload)
        if new <= cur:
            self.bot.log(f"Já está na versão mais recente ({vstr(cur)}).")
            messagebox.showinfo("Atualização", f"Você já está na versão mais recente ({vstr(cur)}).")
            return
        if api_of(remote) > RUNNING_API:
            messagebox.showinfo("Atualização", f"A versão {vstr(new)} precisa de um executável novo.\n"
                                               "Rode o build_exe.bat de novo e substitua o .exe.")
            return
        if not messagebox.askyesno("Atualização disponível",
                                   f"Nova versão {vstr(new)} disponível (atual {vstr(cur)}).\n\n"
                                   "Baixar e instalar agora? O programa vai reiniciar."):
            self.bot.log("Atualização adiada.")
            return
        try:
            compile(remote, "poe2_autopotion_gui.py", "exec")
            with open(SELF_PATH, "r", encoding="utf-8") as f:
                old = f.read()
            with open(os.path.join(BACKUP_DIR, f"poe2_autopotion_gui_{vstr(cur)}.py"), "w", encoding="utf-8", newline="\n") as f:
                f.write(old)
            _prune(BACKUP_DIR, "poe2_autopotion_gui_", 3)
            with open(SELF_PATH + ".bak", "w", encoding="utf-8", newline="\n") as f:
                f.write(old)
            with open(SELF_PATH + ".tmp", "w", encoding="utf-8", newline="\n") as f:
                f.write(remote)
            os.replace(SELF_PATH + ".tmp", SELF_PATH)
        except Exception as e:
            self.bot.log(f"Erro ao instalar a atualização: {e}")
            messagebox.showerror("Atualização", f"Não consegui instalar:\n{e}")
            return
        self.bot.log(f"Atualizado para {vstr(new)}. Reiniciando...")
        self.restart_app()

    def restart_app(self):
        """Fecha e abre de novo (o launcher confere atualizações ao iniciar)."""
        env = dict(os.environ, POE2AP_RESTART="1", PYINSTALLER_RESET_ENVIRONMENT="1")
        args = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable] + sys.argv
        try:
            subprocess.Popen(args, env=env, close_fds=True)
        except Exception as e:
            self.bot.log(f"Não consegui reiniciar: {e}")
            return
        self.shutdown()

    # ---------------------------------------------------------------- bandeja do sistema
    def refresh_tray(self):
        if self.tray is not None:
            self.tray.set_armed(self.bot.armed)

    def on_unmap(self, e):
        if e.widget is self.root:
            self.root.after(200, self.check_minimized)

    def check_minimized(self):
        if self.in_tray or self.root.state() != "iconic" or not self.cfg.get("min_to_tray", True):
            return
        if any(w.winfo_exists() for w in self.floats.values()):
            return  # caixas flutuantes abertas: fica na barra de tarefas
        self.to_tray()

    def to_tray(self):
        try:
            tray = WinTray(self.tray_q.put, lambda: self.bot.armed)
            ok = tray.start()
        except Exception:
            ok = False
        if not ok:
            self.bot.log("Bandeja indisponível; o programa fica minimizado na barra de tarefas.")
            return
        self.tray = tray
        self.root.withdraw()
        self.in_tray = True
        self.bot.log("Na bandeja do sistema (consumo mínimo).")
        self.root.after(1500, trim_memory)

    def from_tray(self):
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        self.in_tray = False
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        try:
            self.root.focus_force()
        except tk.TclError:
            pass

    # ---------------------------------------------------------------- status / laço da interface
    def status_info(self):
        """(texto longo, texto curto para o HUD, cor)"""
        st, cfg = self.bot.state, self.cfg
        tz = self.bot.toast
        if tz and tz["kind"] == "run" and time.time() < tz["until"]:
            return "Ajustando o reconhecimento da tela do jogo - aguarde...", "AJUSTANDO", "#42a5f5"
        if not self.bot.armed:
            return "Desligado", "DESLIGADO", "#9e9e9e"
        if not st["game_found"] and cfg["require_focus"]:
            return "Ligado - PoE2 não encontrado", "SEM JOGO", "#ffb300"
        if not st["focused"]:
            return "Ligado - aguardando o PoE2 em foco", "AGUARDANDO", "#ffb300"
        if not st["hud_ok"]:
            if st["bad_for"] > 15:
                return "HUD não reconhecido - veja Calibração > Ajustar", "HUD?", "#ef5350"
            return "HUD oculto (janela aberta) - pausado", "PAUSADO (janela)", "#ffb300"
        if st["dead"]:
            return "Personagem morto - pausado", "MORTO", "#ffb300"
        return "ATIVO - monitorando", "ATIVO", "#43a047"

    def draw_meter(self, kind, pct):
        cv, lbl = self.meter[kind]
        cv.delete("all")
        cv.create_rectangle(0, 0, 240 * pct / 100.0, 20, fill="#c62828" if kind == "life" else "#1565c0", width=0)
        x = 240 * self.cfg[kind]["threshold"] / 100.0
        cv.create_line(x, 0, x, 20, fill="#ffeb3b", width=2)
        lbl.config(text=f"{pct:.0f}%")

    def drain_log(self):
        new = []
        while not self.bot.logq.empty():
            new.append(self.bot.logq.get_nowait())
        if not new:
            return
        self.log_lines.extend(new)
        append_log(new)
        self.last_log = new[-1][10:].strip()
        if self.logbox is not None:
            try:
                self.logbox.config(state="normal")
                self.logbox.insert("end", "\n".join(new) + "\n")
                total = int(self.logbox.index("end-1c").split(".")[0])
                if total > 300:
                    self.logbox.delete("1.0", f"{total - 300}.0")
                self.logbox.see("end")
                self.logbox.config(state="disabled")
            except tk.TclError:
                self.logbox = None

    def on_tick(self):
        try:
            self.tick += 1
            # tecla global liga/desliga + comandos da bandeja (barato, roda sempre)
            down = key_down(FKEYS.get(self.cfg["toggle_key"], 0x77))
            if down and not self.prev_toggle:
                self.toggle()
            self.prev_toggle = down
            while not self.tray_q.empty():
                cmd = self.tray_q.get_nowait()
                if cmd == "open":
                    self.from_tray()
                elif cmd == "toggle":
                    self.toggle()
                elif cmd == "quit":
                    self.on_close()
                    return

            visible = bool(self.root.winfo_viewable())
            floats_open = any(w.winfo_exists() for w in self.floats.values())
            overlay_want = bool(self.cfg.get("hud_overlay", True) and self.bot.state["game_found"])
            tz = self.bot.toast
            toast_active = bool(tz and time.time() < tz["until"])
            if toast_active:
                self.bot.need_display = True
            period = 3 if (visible or toast_active) else (6 if overlay_want else 20)
            if self.tick % period == 0:
                self.bot.need_display = visible or floats_open or overlay_want or toast_active
                self.bot.idle_ms = self.cfg["idle_poll_ms"] if (visible or floats_open) else max(400, self.cfg["idle_poll_ms"])
                self.drain_log()
                if visible:
                    st = self.bot.state
                    self.draw_meter("life", st["life"])
                    self.draw_meter("mana", st["mana"])
                    self.status.config(text=self.status_info()[0])
                    n = self.bot.counts
                    self.counter.config(text=f"Poções usadas: vida {n['life']} | mana {n['mana']}")
                self.toast.update()
                if overlay_want or self.overlay.shown:
                    self.overlay.update()
                else:
                    self.overlay.hide()
                while not self.upd_q.empty():
                    self.handle_update_result(*self.upd_q.get_nowait())
                if self.bot.cfg_changed:
                    self.bot.cfg_changed = False
                    self.dirty = True
                if self.dirty and self.tick % (period * 10) == 0:
                    save_cfg(self.cfg)
                    self.dirty = False
                if not visible and time.time() - self.last_trim > 180:
                    trim_memory()
                    self.last_trim = time.time()
        except Exception as e:  # nunca deixa o laço da interface morrer
            try:
                self.bot.log(f"Erro na interface: {e}")
            except Exception:
                pass
        self.root.after(60, self.on_tick)

    # ---------------------------------------------------------------- encerramento
    def shutdown(self):
        self.bot.armed = False
        self.bot.stop_ev.set()
        save_cfg(self.cfg)
        if self.tray is not None:
            self.tray.stop()
        self.overlay.destroy()
        self.toast.destroy()
        self.root.destroy()

    def on_close(self):
        self.shutdown()


_MUTEX = None


def acquire_single_instance(wait=0.0):
    """Impede duas cópias abertas (poções duplicadas). Retorna o handle, ou None se já existe outra."""
    try:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        end = time.time() + wait
        while True:
            h = k.CreateMutexW(None, False, "Local\\PoE2AutoPotionMutex")
            if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
                return h
            k.CloseHandle(h)
            if time.time() >= end:
                return None
            time.sleep(0.3)
    except Exception:
        return True


def main():
    global _MUTEX
    enable_dpi_awareness()
    setup_winapi()
    ensure_readme()
    migrate_legacy()
    backup_config()
    _MUTEX = acquire_single_instance(8.0 if os.environ.get("POE2AP_RESTART") else 0.0)
    if _MUTEX is None:
        r = tk.Tk()
        r.withdraw()
        messagebox.showwarning("Auto Potion PoE2", "O programa já está aberto.")
        return
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
