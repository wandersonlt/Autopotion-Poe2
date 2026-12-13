"""
Auto Potion PoE2 - interface gráfica (leitura de tela, nada é injetado no jogo).

Novidades da v1.2:
  * HUD sobre a barra de título do jogo (modo janela): status, vida/mana e o último evento do log.
  * Menus flutuantes (uma caixa separada para cada grupo de ajustes).
  * Minimizar -> bandeja do sistema, com consumo mínimo de CPU/memória.
  * Atualização com confirmação (também pelo menu Sistema).
"""
import base64
import copy
import ctypes
import gc
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.request
from collections import deque
from ctypes import wintypes
from tkinter import messagebox, ttk

import mss
import mss.tools
import numpy as np

APP_VERSION = "1.2.0"
LAUNCHER_API = 2  # versão mínima do .exe/launcher necessária para esta versão do script
# Com o executável, o launcher define POE2AP_DATA (config e modelo do HUD sobrevivem às atualizações)
DATA_DIR = os.environ.get("POE2AP_DATA") or os.path.dirname(os.path.abspath(__file__))
os.makedirs(DATA_DIR, exist_ok=True)
CFG_PATH = os.path.join(DATA_DIR, "config.json")
TEMPLATE_PATH = os.path.join(DATA_DIR, "hud_template.npz")
UPDATE_CFG_PATH = os.path.join(DATA_DIR, "update_config.json")
SELF_PATH = os.path.abspath(__file__)

# ROIs = [x1, y1, x2, y2] relativos ao canto do monitor, na resolução calib_res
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
    "calib_res": [1920, 1080],
    "life": {"roi": [118, 865, 132, 1010], "full_rows": 132, "threshold": 85, "key": "1", "cooldown": 0.6},
    "mana": {"roi": [1795, 865, 1809, 1000], "full_rows": 124, "threshold": 50, "key": "2", "cooldown": 0.6},
}

EXP_ROWS = {"life": 133, "mana": 124}   # altura típica do líquido cheio em 1080p
SCANCODES = {"1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06}
FKEYS = {f"F{i}": 0x6F + i for i in range(5, 13)}


# ====================================================================== config
def load_cfg():
    cfg = copy.deepcopy(DEFAULT)
    if os.path.exists(CFG_PATH):
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                user = json.load(f)
            for k, v in user.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except Exception:
            pass
    return cfg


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


def detect_orb(frame, kind):
    """Acha o orbe no quadro inteiro do monitor. Retorna ROI, full_rows e se estava cheio."""
    H, W = frame.shape[:2]
    exp = EXP_ROWS[kind] * H / 1080.0
    y0 = int(H * 0.79)  # abaixo do chão/efeitos; o topo do orbe fica em ~80% da altura
    # faixa estreita em volta do orbe (evita o frasco ao lado e efeitos vermelhos da tela)
    x0, x1 = (int(W * 0.03), int(W * 0.10)) if kind == "life" else (int(W * 0.90), int(W * 0.97))
    m = MASKS[kind](frame[y0:H, x0:x1])
    cols = m.sum(axis=0)
    if cols.max() < exp * 0.25:
        return None
    cx = int(np.convolve(cols, np.ones(9) / 9.0, "same").argmax())
    hw = max(4, int(7 * W / 1920))
    band = m[:, max(0, cx - hw):cx + hw + 1]
    idx = np.where(band.mean(axis=1) >= 0.5)[0]
    if len(idx) == 0:
        return None
    n, start, end = longest_run(idx)
    full = n >= 0.92 * exp
    bottom = y0 + end
    top = y0 + start if full else bottom - int(exp)
    pad_t, pad_b = int(8 * H / 1080), int(4 * H / 1080)
    roi = [x0 + cx - hw, top - pad_t, x0 + cx + hw + 1, bottom + pad_b]
    return {"roi": roi, "full_rows": int(n if full else exp), "exact": bool(full)}


def scaled_roi(cfg, kind, mon):
    cw, ch = cfg["calib_res"]
    sx, sy = mon["width"] / cw, mon["height"] / ch
    x1, y1, x2, y2 = cfg[kind]["roi"]
    X1, Y1, X2, Y2 = int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy)
    X1, Y1 = max(0, X1), max(0, Y1)
    X2, Y2 = min(mon["width"], max(X2, X1 + 2)), min(mon["height"], max(Y2, Y1 + 2))
    return [X1, Y1, X2, Y2], max(1, int(cfg[kind]["full_rows"] * sy))


def grab_roi(sct, mon, roi):
    x1, y1, x2, y2 = roi
    return np.array(sct.grab({"left": mon["left"] + x1, "top": mon["top"] + y1,
                              "width": x2 - x1, "height": y2 - y1}))


# ====================================================================== visibilidade do HUD do jogo
# Trechos fixos do HUD (estátuas ao lado dos orbes), em coordenadas de 1920x1080.
HUD_PATCH = {"life": [14, 885, 54, 1000], "mana": [1852, 900, 1892, 1000]}


def hud_box(kind, W, H):
    x1, y1, x2, y2 = HUD_PATCH[kind]
    sx, sy = W / 1920.0, H / 1080.0
    return [int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy)]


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


def load_templates():
    try:
        z = np.load(TEMPLATE_PATH)
        return {"life": z["life"], "mana": z["mana"]}
    except Exception:
        return {}


def capture_templates(frame):
    """Grava o modelo do HUD a partir de um quadro inteiro do monitor (HUD visível)."""
    H, W = frame.shape[:2]
    tpl = {}
    for kind in ("life", "mana"):
        x1, y1, x2, y2 = hud_box(kind, W, H)
        v = patch_vec(frame[y1:y2, x1:x2])
        if v is not None and float(v.std()) > 4:
            tpl[kind] = v
    if len(tpl) == 2:
        try:
            np.savez(TEMPLATE_PATH, life=tpl["life"], mana=tpl["mana"])
        except Exception:
            pass
        return tpl
    return {}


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


# ====================================================================== bot (thread de fundo)
class Bot(threading.Thread):
    def __init__(self, cfg):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.armed = False
        self.stop_ev = threading.Event()
        self.req_detect = threading.Event()
        self.logq = queue.Queue()
        self.counts = {"life": 0, "mana": 0}
        self.state = {"life": 0.0, "mana": 0.0, "focused": False, "dead": False,
                      "warn": "", "monitor": 1, "game_found": False, "hud_ok": True}
        self.hwnd = 0
        self.cfg_changed = False
        self.templates = load_templates()
        self.need_display = True   # a interface/HUD precisa das leituras mesmo sem o bot agir
        self.idle_ms = 150

    def log(self, msg):
        self.logq.put(f"{time.strftime('%H:%M:%S')}  {msg}")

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

    def do_detect(self, sct, mon):
        frame = np.array(sct.grab(mon))
        found, notes = {}, []
        for kind in ("life", "mana"):
            r = detect_orb(frame, kind)
            if r is None:
                notes.append(f"{kind}: orbe não encontrado")
                continue
            found[kind] = r
            if not r["exact"]:
                notes.append(f"{kind}: não estava cheio, usei geometria estimada")
        if found:
            self.cfg["calib_res"] = [mon["width"], mon["height"]]
            for kind, r in found.items():
                self.cfg[kind]["roi"] = [int(v) for v in r["roi"]]
                self.cfg[kind]["full_rows"] = r["full_rows"]
            self.cfg_changed = True
            tpl = capture_templates(frame)
            if tpl:
                self.templates = tpl
                self.log("Modelo do HUD gravado (usado para pausar quando houver janelas por cima).")
            else:
                self.log("Aviso: não consegui gravar o modelo do HUD; deixe o HUD visível e detecte de novo.")
            self.log("Orbes detectados: " + ", ".join(found) + (" | " + "; ".join(notes) if notes else ""))
        else:
            self.log("Não achei os orbes. Deixe o jogo visível, com vida e mana cheias, e tente de novo.")

    def run(self):
        below = {"life": 0, "mana": 0}
        last_use = {"life": 0.0, "mana": 0.0}
        last_pick = last_hwnd = 0.0
        zero_since = None
        hud_streak = 0
        hud_prev = True
        mon_idx = 1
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
                    if not ((self.armed and focused) or self.need_display or self.req_detect.is_set()):
                        below["life"] = below["mana"] = 0
                        time.sleep(0.15)
                        continue

                    if t - last_pick > 1.5:
                        mon_idx = self.pick_monitor(sct)
                        self.state["monitor"] = mon_idx
                        last_pick = t
                    mon = sct.monitors[mon_idx]

                    if self.req_detect.is_set():
                        self.req_detect.clear()
                        self.do_detect(sct, mon)

                    pct = {}
                    for kind in ("life", "mana"):
                        roi, full = scaled_roi(cfg, kind, mon)
                        pct[kind] = min(100.0, fill_rows(grab_roi(sct, mon, roi), kind) / full * 100.0)

                    # os orbes estão visíveis? (compara trechos fixos do HUD com o modelo gravado)
                    if cfg.get("hud_check", True):
                        if not self.templates and pct["life"] > 1.0 and pct["mana"] > 1.0:
                            self.templates = capture_templates(np.array(sct.grab(mon)))
                            if self.templates:
                                self.log("Modelo do HUD gravado automaticamente.")
                        seen = bool(self.templates)
                        if seen:
                            for kind in ("life", "mana"):
                                x1, y1, x2, y2 = hud_box(kind, mon["width"], mon["height"])
                                v = patch_vec(grab_roi(sct, mon, [x1, y1, x2, y2]))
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

                    # aviso de recorte errado: nada lido nos dois orbes por 3 s com o jogo em foco
                    if hud_ok and focused and pct["life"] <= 1.0 and pct["mana"] <= 1.0:
                        zero_since = zero_since or t
                        warn = "Orbes não encontrados - use 'Auto-detectar orbes'" if t - zero_since > 3 else ""
                    else:
                        zero_since, warn = None, ""
                    self.state.update(life=pct["life"], mana=pct["mana"], dead=dead, warn=warn, hud_ok=hud_ok)

                    for kind in ("life", "mana"):
                        c = cfg[kind]
                        if not (self.armed and focused and hud_ok and not dead) or pct[kind] >= c["threshold"]:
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
        self.font = tkfont.Font(font=self.txt.cget("font"))
        w.update_idletasks()
        try:  # não rouba cliques nem foco: a barra de título continua funcionando
            u = ctypes.windll.user32
            wid = w.winfo_id()
            h = u.GetParent(wid) or wid
            ex = u.GetWindowLongW(h, -20)
            u.SetWindowLongW(h, -20, ex | 0x80000 | 0x20 | 0x80 | 0x08000000)
        except Exception:
            pass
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


# ====================================================================== interface
MENUS = [("pocoes", "Poções"), ("auto", "Automação"), ("perf", "Desempenho"), ("hud", "HUD e janelas"),
         ("calib", "Calibração"), ("log", "Log"), ("sys", "Sistema / atualização")]


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_cfg()
        first_run = not os.path.exists(CFG_PATH)
        self.bot = Bot(self.cfg)
        self.overlay = Overlay(self)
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
        if first_run:
            self.bot.log("Primeira execução: detectando orbes...")
            root.after(1500, self.bot.req_detect.set)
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
        ttk.Button(f, text="Auto-detectar orbes", width=28, command=self.detect).grid(row=0, column=0, padx=6, pady=4)
        ttk.Button(f, text="Pré-visualizar recortes", width=28, command=self.preview).grid(row=1, column=0, padx=6, pady=4)
        ttk.Button(f, text="Restaurar padrões", width=28, command=self.reset).grid(row=2, column=0, padx=6, pady=4)
        ttk.Label(f, text="Para a detecção mais precisa, use com vida e mana cheias\n"
                          "e sem janelas abertas por cima do HUD do jogo.",
                  foreground="#666").grid(row=3, column=0, padx=6, pady=(6, 0))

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
        ttk.Checkbutton(f, text="Verificar atualizações ao iniciar (pede confirmação)", variable=self.v["upd_auto"],
                        command=self.save_upd).grid(row=2, column=0, columnspan=2, sticky="w", padx=6, pady=3)
        ttk.Label(f, text="Fonte das atualizações\n(link raw do GitHub ou pasta)").grid(row=3, column=0, sticky="w", padx=6)
        e = ttk.Entry(f, width=48, textvariable=self.v["upd_src"])
        e.grid(row=3, column=1, padx=6, pady=4)
        e.bind("<FocusOut>", lambda _e: self.save_upd())
        e.bind("<Return>", lambda _e: self.save_upd())
        bt = ttk.Frame(f)
        bt.grid(row=4, column=0, columnspan=2, pady=(8, 0))
        ttk.Button(bt, text="Reiniciar programa", command=self.restart_app).grid(row=0, column=0, padx=4)
        ttk.Button(bt, text="Abrir pasta de dados", command=self.open_data).grid(row=0, column=1, padx=4)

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
        self.bot.log("Detectando orbes...")
        self.bot.req_detect.set()

    def reset(self):
        self.cfg.clear()
        self.cfg.update(copy.deepcopy(DEFAULT))
        self.load_vars()
        self.dirty = True
        self.bot.log("Padrões restaurados (use 'Auto-detectar orbes' se os recortes não baterem).")

    def clear_log(self):
        self.log_lines.clear()
        self.last_log = ""
        if self.logbox is not None:
            self.logbox.config(state="normal")
            self.logbox.delete("1.0", "end")
            self.logbox.config(state="disabled")

    def open_data(self):
        try:
            os.startfile(DATA_DIR)  # type: ignore[attr-defined]
        except Exception as e:
            self.bot.log(f"Não consegui abrir a pasta: {e}")

    def preview(self):
        try:
            with mss.mss() as s:
                idx = self.bot.state["monitor"]
                mon = s.monitors[idx if idx < len(s.monitors) else 1]
                y0 = int(mon["height"] * 0.70)
                shot = s.grab({"left": mon["left"], "top": mon["top"] + y0,
                               "width": mon["width"], "height": mon["height"] - y0})
                png = mss.tools.to_png(shot.rgb, shot.size)
            top = tk.Toplevel(self.root)
            top.title("Pré-visualização dos recortes (ciano = vida, verde = mana)")
            k = 2
            img = tk.PhotoImage(data=base64.b64encode(png)).subsample(k, k)
            self.preview_img = img
            cv = tk.Canvas(top, width=img.width(), height=img.height(), highlightthickness=0)
            cv.pack()
            cv.create_image(0, 0, anchor="nw", image=img)
            for kind, color in (("life", "#00ffff"), ("mana", "#00ff00")):
                roi, _ = scaled_roi(self.cfg, kind, mon)
                x1, y1, x2, y2 = roi
                cv.create_rectangle(x1 / k, (y1 - y0) / k, x2 / k, (y2 - y0) / k, outline=color, width=2)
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
        remote, cur, new = payload, version_of(open(SELF_PATH, encoding="utf-8").read()), version_of(payload)
        if new <= cur:
            self.bot.log(f"Já está na versão mais recente ({vstr(cur)}).")
            messagebox.showinfo("Atualização", f"Você já está na versão mais recente ({vstr(cur)}).")
            return
        if api_of(remote) > LAUNCHER_API:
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
    def make_icon(self, color):
        from PIL import Image, ImageDraw
        im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.ellipse((4, 4, 60, 60), fill=color, outline=(255, 255, 255, 255), width=3)
        return im

    def tray_color(self):
        return (67, 160, 71, 255) if self.bot.armed else (158, 158, 158, 255)

    def refresh_tray(self):
        if self.tray is None:
            return
        try:
            self.tray.icon = self.make_icon(self.tray_color())
            self.tray.title = f"Auto Potion PoE2 - {'LIGADO' if self.bot.armed else 'desligado'}"
        except Exception:
            pass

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
            import pystray
            q = self.tray_q
            menu = pystray.Menu(
                pystray.MenuItem("Abrir", lambda i, it: q.put("open"), default=True),
                pystray.MenuItem(lambda it: "Desligar bot" if self.bot.armed else "Ligar bot",
                                 lambda i, it: q.put("toggle")),
                pystray.MenuItem("Sair", lambda i, it: q.put("quit")))
            self.tray = pystray.Icon("PoE2AutoPotion", self.make_icon(self.tray_color()),
                                     f"Auto Potion PoE2 - {'LIGADO' if self.bot.armed else 'desligado'}", menu)
            self.tray.run_detached()
        except Exception as e:
            self.tray = None
            self.bot.log(f"Bandeja indisponível ({e}); fica minimizado na barra de tarefas.")
            return
        self.root.withdraw()
        self.in_tray = True
        self.bot.log("Na bandeja do sistema (consumo mínimo).")
        self.root.after(1500, trim_memory)

    def from_tray(self):
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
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
        if not self.bot.armed:
            return "Desligado", "DESLIGADO", "#9e9e9e"
        if st["warn"]:
            return st["warn"], "ORBES?", "#ef5350"
        if not st["game_found"] and cfg["require_focus"]:
            return "Ligado - PoE2 não encontrado", "SEM JOGO", "#ffb300"
        if not st["focused"]:
            return "Ligado - aguardando o PoE2 em foco", "AGUARDANDO", "#ffb300"
        if not st["hud_ok"]:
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
            period = 3 if visible else (6 if overlay_want else 20)
            if self.tick % period == 0:
                self.bot.need_display = visible or floats_open or overlay_want
                self.bot.idle_ms = self.cfg["idle_poll_ms"] if (visible or floats_open) else max(400, self.cfg["idle_poll_ms"])
                self.drain_log()
                if visible:
                    st = self.bot.state
                    self.draw_meter("life", st["life"])
                    self.draw_meter("mana", st["mana"])
                    self.status.config(text=self.status_info()[0])
                    n = self.bot.counts
                    self.counter.config(text=f"Poções usadas: vida {n['life']} | mana {n['mana']}")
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
            try:
                self.tray.stop()
            except Exception:
                pass
        self.overlay.destroy()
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
