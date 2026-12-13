"""
Auto Potion PoE2 - com interface gráfica (leitura de tela, nada é injetado no jogo).

Instalação:   pip install mss numpy
Execução:     python poe2_autopotion_gui.py

Como funciona:
  * Lê a altura do líquido nos orbes de vida (vermelho) e mana (azul) -> % direta, sem depender do valor máximo.
  * Só aperta as teclas quando o PoE2 está em foco (pausa sozinho ao sair do jogo e volta ao entrar).
  * Descobre sozinho em qual monitor o jogo está e escala os recortes se a resolução mudar.
  * Na primeira execução tenta detectar os orbes automaticamente.
"""
import base64
import copy
import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from tkinter import messagebox, ttk

import mss
import mss.tools
import numpy as np

APP_VERSION = "1.1.0"
# Com o executável, o launcher define POE2AP_DATA (config e modelo do HUD sobrevivem às atualizações)
DATA_DIR = os.environ.get("POE2AP_DATA") or os.path.dirname(os.path.abspath(__file__))
os.makedirs(DATA_DIR, exist_ok=True)
CFG_PATH = os.path.join(DATA_DIR, "config.json")
TEMPLATE_PATH = os.path.join(DATA_DIR, "hud_template.npz")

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


# ====================================================================== visibilidade do HUD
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
        last_pick = last_hwnd = last_state_log = 0.0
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
                    if t - last_pick > 1.5:
                        mon_idx = self.pick_monitor(sct)
                        self.state["monitor"] = mon_idx
                        last_pick = t
                    mon = sct.monitors[mon_idx]

                    if self.req_detect.is_set():
                        self.req_detect.clear()
                        self.do_detect(sct, mon)

                    fg = ctypes.windll.user32.GetForegroundWindow()
                    focused = (not cfg["require_focus"]) or (bool(self.hwnd) and fg == self.hwnd)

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
                    self.state.update(life=pct["life"], mana=pct["mana"], focused=focused, dead=dead, warn=warn, hud_ok=hud_ok)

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
                    time.sleep((cfg["poll_ms"] if focused else cfg["idle_poll_ms"]) / 1000.0)
                except Exception as e:  # não derruba o bot por um erro de captura
                    if not err_logged:
                        self.log(f"Erro na leitura: {e}")
                        err_logged = True
                    time.sleep(0.5)


# ====================================================================== interface
class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_cfg()
        first_run = not os.path.exists(CFG_PATH)
        self.bot = Bot(self.cfg)
        self.loading = True
        self.dirty = False
        self.prev_toggle = False
        self.tick = 0
        self.v = {}
        self.preview_img = None

        root.title(f"Auto Potion PoE2 v{APP_VERSION}")
        root.resizable(False, False)
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        self.build()
        self.load_vars()
        self.loading = False
        self.bot.start()
        if first_run:
            self.bot.log("Primeira execução: detectando orbes...")
            root.after(1500, self.bot.req_detect.set)
        if self.cfg.get("auto_start"):
            self.set_armed(True)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(50, self.on_tick)

    # ---------------------------------------------------------------- construção
    def build(self):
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

        pots = ttk.LabelFrame(main, text="Poções")
        pots.grid(row=3, column=0, columnspan=2, sticky="ew", **pad)
        ttk.Label(pots, text="Usar abaixo de (%)").grid(row=0, column=1)
        ttk.Label(pots, text="Tecla").grid(row=0, column=2)
        ttk.Label(pots, text="Intervalo (s)").grid(row=0, column=3)
        for r, (kind, name) in enumerate((("life", "Vida"), ("mana", "Mana")), 1):
            ttk.Label(pots, text=name).grid(row=r, column=0, **pad)
            self.v[f"{kind}_thr"] = tk.IntVar()
            tk.Scale(pots, from_=1, to=99, orient="horizontal", length=170, variable=self.v[f"{kind}_thr"],
                     command=lambda _v: self.sync()).grid(row=r, column=1, **pad)
            self.v[f"{kind}_key"] = tk.StringVar()
            cb = ttk.Combobox(pots, width=3, state="readonly", values=list(SCANCODES), textvariable=self.v[f"{kind}_key"])
            cb.grid(row=r, column=2, **pad)
            cb.bind("<<ComboboxSelected>>", lambda _e: self.sync())
            self.v[f"{kind}_cd"] = tk.StringVar()
            sp = ttk.Spinbox(pots, from_=0.2, to=5.0, increment=0.1, width=5, textvariable=self.v[f"{kind}_cd"],
                             command=self.sync)
            sp.grid(row=r, column=3, **pad)
            sp.bind("<KeyRelease>", lambda _e: self.sync())

        auto = ttk.LabelFrame(main, text="Automação")
        auto.grid(row=4, column=0, columnspan=2, sticky="ew", **pad)
        self.v["focus"] = tk.BooleanVar()
        self.v["topmost"] = tk.BooleanVar()
        self.v["auto_start"] = tk.BooleanVar()
        self.v["hud"] = tk.BooleanVar()
        for r, (key, text) in enumerate((("focus", "Só agir com o PoE2 em foco (recomendado)"),
                                         ("hud", "Pausar se os orbes não estiverem visíveis (janelas abertas)"),
                                         ("auto_start", "Ligar o bot ao abrir o programa"),
                                         ("topmost", "Manter esta janela sempre no topo"))):
            ttk.Checkbutton(auto, text=text, variable=self.v[key], command=self.sync).grid(
                row=r, column=0, columnspan=4, sticky="w", **pad)
        ttk.Label(auto, text="Monitor do jogo").grid(row=4, column=0, sticky="w", **pad)
        self.v["monitor"] = tk.StringVar()
        mcb = ttk.Combobox(auto, width=22, state="readonly", textvariable=self.v["monitor"],
                           values=["Automático (onde o jogo está)", "1", "2", "3", "4"])
        mcb.grid(row=4, column=1, columnspan=3, sticky="w", **pad)
        mcb.bind("<<ComboboxSelected>>", lambda _e: self.sync())
        ttk.Label(auto, text="Tecla liga/desliga").grid(row=5, column=0, sticky="w", **pad)
        self.v["toggle"] = tk.StringVar()
        tcb = ttk.Combobox(auto, width=5, state="readonly", textvariable=self.v["toggle"], values=list(FKEYS))
        tcb.grid(row=5, column=1, sticky="w", **pad)
        tcb.bind("<<ComboboxSelected>>", lambda _e: self.sync())

        perf = ttk.LabelFrame(main, text="Desempenho")
        perf.grid(row=5, column=0, columnspan=2, sticky="ew", **pad)
        ttk.Label(perf, text="Leitura (ms)").grid(row=0, column=0, **pad)
        self.v["poll"] = tk.StringVar()
        p1 = ttk.Spinbox(perf, from_=5, to=100, increment=5, width=5, textvariable=self.v["poll"], command=self.sync)
        p1.grid(row=0, column=1, **pad)
        p1.bind("<KeyRelease>", lambda _e: self.sync())
        ttk.Label(perf, text="Confirmações").grid(row=0, column=2, **pad)
        self.v["confirm"] = tk.StringVar()
        p2 = ttk.Spinbox(perf, from_=1, to=5, increment=1, width=4, textvariable=self.v["confirm"], command=self.sync)
        p2.grid(row=0, column=3, **pad)
        p2.bind("<KeyRelease>", lambda _e: self.sync())

        bt = ttk.Frame(main)
        bt.grid(row=6, column=0, columnspan=2, **pad)
        ttk.Button(bt, text="Auto-detectar orbes", command=self.detect).grid(row=0, column=0, padx=3)
        ttk.Button(bt, text="Pré-visualizar", command=self.preview).grid(row=0, column=1, padx=3)
        ttk.Button(bt, text="Restaurar padrões", command=self.reset).grid(row=0, column=2, padx=3)
        ttk.Button(bt, text="Reiniciar / atualizar", command=self.restart_app).grid(row=0, column=3, padx=3)
        ttk.Label(main, text="Dica: para a detecção mais precisa, use com vida e mana cheias.",
                  foreground="#666").grid(row=7, column=0, columnspan=2)

        self.logbox = tk.Text(main, height=8, width=58, state="disabled", bg="#1b1b1b", fg="#ddd",
                              font=("Consolas", 9))
        self.logbox.grid(row=8, column=0, columnspan=2, **pad)

    # ---------------------------------------------------------------- config <-> interface
    def load_vars(self):
        c = self.cfg
        self.loading = True
        for kind in ("life", "mana"):
            self.v[f"{kind}_thr"].set(c[kind]["threshold"])
            self.v[f"{kind}_key"].set(c[kind]["key"])
            self.v[f"{kind}_cd"].set(str(c[kind]["cooldown"]))
        self.v["focus"].set(c["require_focus"])
        self.v["topmost"].set(c["topmost"])
        self.v["hud"].set(c.get("hud_check", True))
        self.v["auto_start"].set(c["auto_start"])
        self.v["monitor"].set("Automático (onde o jogo está)" if c["monitor"] == "auto" else str(c["monitor"]))
        self.v["toggle"].set(c["toggle_key"])
        self.v["poll"].set(str(c["poll_ms"]))
        self.v["confirm"].set(str(c["confirm_reads"]))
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
            c["topmost"] = bool(v["topmost"].get())
            c["hud_check"] = bool(v["hud"].get())
            c["auto_start"] = bool(v["auto_start"].get())
            m = v["monitor"].get()
            c["monitor"] = "auto" if m.startswith("Auto") else int(m)
            c["toggle_key"] = v["toggle"].get() if v["toggle"].get() in FKEYS else "F8"
            c["poll_ms"] = max(5, int(float(v["poll"].get())))
            c["confirm_reads"] = max(1, int(float(v["confirm"].get())))
        except (ValueError, tk.TclError):
            return
        self.root.attributes("-topmost", c["topmost"])
        self.dirty = True

    # ---------------------------------------------------------------- ações
    def set_armed(self, on):
        self.bot.armed = on
        if on:
            self.btn.config(text="DESLIGAR", bg="#c62828", activebackground="#d32f2f")
        else:
            self.btn.config(text="LIGAR", bg="#2e7d32", activebackground="#388e3c")
        self.bot.log("Bot LIGADO" if on else "Bot DESLIGADO")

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

    def restart_app(self):
        """Fecha e abre de novo; o launcher (executável) baixa a atualização ao iniciar."""
        env = dict(os.environ, POE2AP_RESTART="1", PYINSTALLER_RESET_ENVIRONMENT="1")
        args = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable] + sys.argv
        self.bot.armed = False
        self.bot.stop_ev.set()
        save_cfg(self.cfg)
        try:
            subprocess.Popen(args, env=env, close_fds=True)
        except Exception as e:
            self.bot.log(f"Não consegui reiniciar: {e}")
            return
        self.root.destroy()

    # ---------------------------------------------------------------- laço da interface
    def draw_meter(self, kind, pct):
        cv, lbl = self.meter[kind]
        cv.delete("all")
        cv.create_rectangle(0, 0, 240 * pct / 100.0, 20, fill="#c62828" if kind == "life" else "#1565c0", width=0)
        x = 240 * self.cfg[kind]["threshold"] / 100.0
        cv.create_line(x, 0, x, 20, fill="#ffeb3b", width=2)
        lbl.config(text=f"{pct:.0f}%")

    def on_tick(self):
        self.tick += 1
        # tecla global liga/desliga
        vk = FKEYS.get(self.cfg["toggle_key"], 0x77)
        down = key_down(vk)
        if down and not self.prev_toggle:
            self.toggle()
        self.prev_toggle = down

        if self.tick % 2 == 0:
            st = self.bot.state
            self.draw_meter("life", st["life"])
            self.draw_meter("mana", st["mana"])
            if not self.bot.armed:
                text = "Desligado"
            elif st["warn"]:
                text = st["warn"]
            elif st["focused"] and not st["hud_ok"]:
                text = "HUD oculto (janela aberta) - pausado"
            elif st["dead"]:
                text = "Personagem morto - pausado"
            elif not st["game_found"] and self.cfg["require_focus"]:
                text = "Ligado - PoE2 não encontrado"
            elif not st["focused"]:
                text = "Ligado - aguardando o PoE2 em foco"
            else:
                text = "ATIVO - monitorando"
            self.status.config(text=text)
            n = self.bot.counts
            self.counter.config(text=f"Poções usadas: vida {n['life']} | mana {n['mana']}")

            lines = []
            while not self.bot.logq.empty():
                lines.append(self.bot.logq.get_nowait())
            if lines:
                self.logbox.config(state="normal")
                self.logbox.insert("end", "\n".join(lines) + "\n")
                total = int(self.logbox.index("end-1c").split(".")[0])
                if total > 300:
                    self.logbox.delete("1.0", f"{total - 300}.0")
                self.logbox.see("end")
                self.logbox.config(state="disabled")

        if self.bot.cfg_changed:
            self.bot.cfg_changed = False
            self.dirty = True
        if self.tick % 20 == 0 and self.dirty:
            save_cfg(self.cfg)
            self.dirty = False
        self.root.after(50, self.on_tick)

    def on_close(self):
        self.bot.armed = False
        self.bot.stop_ev.set()
        save_cfg(self.cfg)
        self.root.destroy()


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
