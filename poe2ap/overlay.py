"""HUD sobre a barra de título do jogo (modo janela) e aviso grande 'Ajustando... aguarde'.
Cores, fontes e formato vêm do tema.json."""
import ctypes
import time
import tkinter as tk
from ctypes import wintypes

try:  # opcional: o .exe antigo pode não trazer este módulo
    import tkinter.font as tkfont
except Exception:
    tkfont = None

from .winapi import game_geometry, make_click_through


class Overlay:
    def __init__(self, app):
        self.app = app
        self.win = None
        self.geo = ""
        self.shown = False
        self.alpha = None
        self.font = None
        self._style_sig = None

    @property
    def th(self):
        return self.app.theme

    def ensure(self):
        if self.win is not None:
            return
        w = tk.Toplevel(self.app.root)
        w._tema = "ignorar"
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        self.inner = tk.Frame(w)
        self.inner.pack(fill="both", expand=True, padx=1, pady=1)
        self.dot = tk.Label(self.inner, text="\u25CF")
        self.dot.pack(side="left", padx=(6, 2))
        self.txt = tk.Label(self.inner, text="", anchor="w")
        self.txt.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.win = w
        self.restyle(force=True)
        w.update_idletasks()
        make_click_through(w)

    def restyle(self, force=False):
        th = self.th
        h = th.get("hud", {})
        sig = (h.get("fundo"), h.get("borda"), h.get("texto"), tuple(h.get("fonte", [])))
        if sig == self._style_sig and not force:
            return
        self._style_sig = sig
        bg, border, fg = th.c(h.get("fundo", "fundo")), th.c(h.get("borda", "borda_forte")), th.c(h.get("texto", "texto"))
        font = tuple(h.get("fonte", ["Segoe UI", 9, "bold"]))
        self.win.configure(bg=border)
        self.inner.configure(bg=bg)
        self.dot.configure(bg=bg, font=(font[0], font[1] + 1))
        self.txt.configure(bg=bg, fg=fg, font=font)
        self.font = tkfont.Font(font=font) if tkfont else None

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

    def text_for(self):
        th, cfg, st = self.th, self.app.cfg, self.app.bot.state
        _long, short, color = self.app.status_info()
        log = ""
        if cfg.get("hud_show_log", True) and self.app.last_log:
            log = th.get("hud.separador_log", "  |  ") + self.app.last_log
        fmt = th.get("hud.formato", "{status}  |  HP {vida}%   MP {mana}%{log}")
        try:
            return fmt.format(status=short, vida=f"{st['life']:.0f}", mana=f"{st['mana']:.0f}", log=log), color
        except (KeyError, IndexError, ValueError):
            return f"{short} | HP {st['life']:.0f}%  MP {st['mana']:.0f}%{log}", color

    def update(self):
        cfg, th = self.app.cfg, self.th
        if not cfg.get("hud_overlay", True):
            self.hide()
            return
        g = game_geometry(self.app.bot.hwnd)
        if not g or not self.game_visible(g):
            self.hide()
            return
        s = g["scale"]
        hud = th.get("hud", {})
        if g["caption"]:  # modo janela: fica sobre a barra de título, entre o nome e os botões
            h, y = g["cap"], g["cy"] - g["cap"]
            x = g["cx"] + int(hud.get("inicio_x", 130) * s)
            avail = g["cw"] - int((hud.get("inicio_x", 130) + hud.get("reserva_direita", 150)) * s)
        else:             # sem barra de título: faixa discreta no topo da janela
            h, y = int(hud.get("altura_sem_titulo", 22) * s), g["cy"]
            avail = min(g["cw"], int(hud.get("largura_max", 720) * s))
            x = g["cx"] + (g["cw"] - avail) // 2
        if avail < int(160 * s):
            self.hide()
            return
        w = min(avail, int(hud.get("largura_max", 720) * s))
        self.ensure()
        self.restyle()
        geo = f"{w}x{h}+{x}+{y}"
        if geo != self.geo:
            self.win.geometry(geo)
            self.geo = geo
        alpha = max(40, min(100, int(cfg.get("hud_alpha", 92))))
        if alpha != self.alpha:
            self.win.attributes("-alpha", alpha / 100.0)
            self.alpha = alpha
        text, color = self.text_for()
        self.dot.config(fg=th.status_color(color))
        self.txt.config(text=self.fit(text, w - 34))
        if not self.shown:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self.shown = True


class Toast:
    """Aviso grande no topo da área do jogo (ex.: 'Ajustando o reconhecimento... aguarde')."""
    KIND = {"run": "executando", "done": "concluido", "fail": "falha"}

    def __init__(self, app):
        self.app = app
        self.win = None
        self.shown = False
        self.sig = None

    def ensure(self):
        if self.win is not None:
            return
        w = tk.Toplevel(self.app.root)
        w._tema = "ignorar"
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        self.frame = tk.Frame(w, padx=2, pady=2)
        self.frame.pack()
        self.lbl = tk.Label(self.frame, text="", padx=20, pady=11, justify="center")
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
        th = self.app.theme
        self.ensure()
        bg, fg = th.pair("aviso." + self.KIND.get(tz["kind"], "executando"))
        rect = self.app.bot.state.get("rect")
        sig = (tz["kind"], tz["text"], rect, bg, fg)
        if sig != self.sig:
            wrap = int((rect[2] if rect else self.app.root.winfo_screenwidth()) * th.get("aviso.largura_texto", 0.6))
            self.lbl.config(text=tz["text"], bg=bg, fg=fg, wraplength=max(300, wrap),
                            font=tuple(th.get("aviso.fonte", ["Segoe UI", 12, "bold"])))
            self.frame.config(bg=th.c("dourado"))
            self.win.configure(bg=th.c("dourado"))
            self.win.update_idletasks()
            w = self.frame.winfo_reqwidth()
            if rect:
                x, y = rect[0] + (rect[2] - w) // 2, rect[1] + int(rect[3] * th.get("aviso.posicao_y", 0.06))
            else:
                x, y = (self.app.root.winfo_screenwidth() - w) // 2, 60
            self.win.geometry(f"+{max(0, x)}+{max(0, y)}")
            self.sig = sig
        if not self.shown:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self.shown = True
