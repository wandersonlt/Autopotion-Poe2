"""Interface: janela principal e menus flutuantes.
Aparência -> tema.json | Textos -> textos.json | Lógica de leitura -> vision.py / bot.py"""
import base64
import copy
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import messagebox, ttk

import mss
import mss.tools

from .bot import Bot
from .config import DEFAULT, load_cfg, load_update_cfg, save_cfg, save_update_cfg
from .overlay import Overlay, Toast
from .paths import CAL_DIR, CONFIG_DIR, CFG_PATH, HOME, append_log
from .textos import T, raw
from .theme import Theme, apply_ttk, restyle_tree
from .tray import WinTray
from .version import __version__
from .vision import box_in_frame, client_rect, profile_dir
from .winapi import FKEYS, SCANCODES, key_down, trim_memory


def linha(parent):
    """Fio fino dourado (separador)."""
    f = tk.Frame(parent, height=1)
    f._tema = "linha"
    return f


class App:
    def __init__(self, root, updater=None):
        self.root = root
        self.updater = updater          # objeto com plan()/apply()/explain() (vem do arquivo de entrada)
        self.cfg, needs_adjust = load_cfg()
        first_run = not os.path.exists(CFG_PATH)
        self.theme = Theme()
        apply_ttk(root, self.theme)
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

        root.title(T("app.janela", versao=__version__))
        root.resizable(False, False)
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

    # ---------------------------------------------------------------- variáveis <-> configuração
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
        v["monitor"].set(T("menus.auto.monitor_auto") if c["monitor"] == "auto" else str(c["monitor"]))
        v["toggle"].set(c["toggle_key"])
        v["poll"].set(str(c["poll_ms"]))
        v["idle"].set(str(c["idle_poll_ms"]))
        v["confirm"].set(str(c["confirm_reads"]))
        u = load_update_cfg()
        v["upd_auto"].set(bool(u.get("auto_update", True)))
        v["upd_src"].set(u.get("update_source", ""))
        self.root.attributes("-topmost", bool(c["topmost"]))
        self.loading = False

    def sync_cfg(self, *_):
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
            c["monitor"] = "auto" if m == T("menus.auto.monitor_auto") else int(m)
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
        th = self.theme
        J = th.get("janela", {})
        main = ttk.Frame(self.root, padding=J.get("preenchimento", 12))
        main.grid()
        self.main = main
        ttk.Label(main, text=T("app.titulo"), style="Titulo.TLabel").grid(row=0, column=0, columnspan=2)
        ttk.Label(main, text=T("app.subtitulo"), style="Suave.TLabel").grid(row=1, column=0, columnspan=2, pady=(0, 6))
        linha(main).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))

        self.btn = ttk.Button(main, text=T("principal.ligar"), style="Ligar.TButton",
                              width=J.get("largura_botao_principal", 26), command=self.toggle)
        self.btn.grid(row=3, column=0, columnspan=2, pady=(2, 8))

        srow = ttk.Frame(main)
        srow.grid(row=4, column=0, columnspan=2, pady=(0, 8))
        self.dot_cv = tk.Canvas(srow, width=14, height=14, highlightthickness=0)
        self.dot_cv._tema = "ponto"
        self.dot_cv.pack(side="left", padx=(0, 6))
        self.dot_id = self.dot_cv.create_oval(2, 2, 12, 12, fill="#777", width=0)
        self.status = ttk.Label(srow, text="", style="Status.TLabel")
        self.status.pack(side="left")

        meters = ttk.LabelFrame(main, text=T("principal.medidores"), padding=(8, 6))
        meters.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self.mw, self.mh = J.get("largura_medidor", 270), J.get("altura_medidor", 20)
        self.meter = {}
        for r, kind in enumerate(("life", "mana")):
            ttk.Label(meters, text=T("principal." + ("vida" if kind == "life" else "mana")), width=5).grid(
                row=r, column=0, padx=4, pady=4, sticky="w")
            cv = tk.Canvas(meters, width=self.mw, height=self.mh, highlightthickness=1)
            cv.grid(row=r, column=1, padx=4, pady=4)
            lbl = ttk.Label(meters, text="0%", width=5, anchor="e")
            lbl.grid(row=r, column=2, padx=4, pady=4)
            self.meter[kind] = (cv, lbl)
        self.counter = ttk.Label(meters, text="", style="Suave.TLabel")
        self.counter.grid(row=2, column=0, columnspan=3, pady=(2, 0))

        menus = ttk.LabelFrame(main, text=T("principal.ajustes"), padding=(8, 6))
        menus.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        for i, key in enumerate(raw("ordem_menus", [])):
            ttk.Button(menus, text=T(f"menus.{key}.botao"), width=J.get("largura_botao_menu", 21),
                       command=lambda k=key: self.toggle_menu(k)).grid(row=i // 2, column=i % 2, padx=4, pady=3)
        ttk.Label(main, text=T("app.dica"), style="Suave.TLabel").grid(row=7, column=0, columnspan=2)
        restyle_tree(self.root, th)
        self.draw_meter("life", 0)
        self.draw_meter("mana", 0)

    # ---------------------------------------------------------------- menus flutuantes
    def toggle_menu(self, key):
        w = self.floats.get(key)
        if w is not None and w.winfo_exists():
            self.close_menu(key)
        else:
            self.open_menu(key)

    def open_menu(self, key):
        th = self.theme
        w = tk.Toplevel(self.root)
        w.title(f"{T(f'menus.{key}.titulo')}  -  Auto Potion")
        w.resizable(False, False)
        w.configure(bg=th.c("painel"))
        if self.cfg.get("float_topmost", True):
            w.attributes("-topmost", True)
        frame = ttk.Frame(w, padding=th.get("janela.preenchimento", 12))
        frame.pack()
        ttk.Label(frame, text=T(f"menus.{key}.titulo"), style="MenuTitulo.TLabel").pack(anchor="w")
        ttk.Label(frame, text=T(f"menus.{key}.descricao"), style="Suave.TLabel", justify="left",
                  wraplength=th.get("janela.largura_descricao_menu", 430)).pack(anchor="w", pady=(2, 6))
        linha(frame).pack(fill="x", pady=(0, 8))
        body = ttk.Frame(frame)
        body.pack(anchor="w")
        getattr(self, f"menu_{key}")(body)
        restyle_tree(w, th)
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

    def check(self, f, key, text, row, **kw):
        ttk.Checkbutton(f, text=text, variable=self.v[key], command=self.sync_cfg).grid(
            row=row, column=0, columnspan=2, sticky="w", padx=4, pady=3, **kw)

    def spin(self, f, row, label, key, lo, hi, inc):
        ttk.Label(f, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=4)
        sp = ttk.Spinbox(f, from_=lo, to=hi, increment=inc, width=7, textvariable=self.v[key], command=self.sync_cfg)
        sp.grid(row=row, column=1, padx=8, sticky="w")
        sp.bind("<KeyRelease>", lambda _e: self.sync_cfg())

    def scale(self, f, from_, to, length, variable):
        """Controle deslizante inteiro com o valor ao lado."""
        box = ttk.Frame(f)
        lbl = ttk.Label(box, width=3, anchor="e", text=str(variable.get()))

        def cmd(v):
            n = int(round(float(v)))
            if variable.get() != n:
                variable.set(n)
            lbl.config(text=str(n))
            self.sync_cfg()

        ttk.Scale(box, from_=from_, to=to, length=length, orient="horizontal", variable=variable,
                  command=cmd).pack(side="left")
        lbl.pack(side="left", padx=(8, 0))
        return box

    def menu_pocoes(self, f):
        for c, k in enumerate(("", "usar_abaixo", "tecla", "intervalo")):
            ttk.Label(f, text=T(f"menus.pocoes.{k}") if k else "", style="Subtitulo.TLabel").grid(row=0, column=c, padx=6)
        for r, kind in enumerate(("life", "mana"), 1):
            ttk.Label(f, text=T("menus.pocoes." + ("vida" if kind == "life" else "mana")),
                      style="Subtitulo.TLabel").grid(row=r, column=0, padx=6, pady=6, sticky="w")
            self.scale(f, 1, 99, 190, self.v[f"{kind}_thr"]).grid(row=r, column=1, padx=6, pady=4)
            cb = ttk.Combobox(f, width=3, state="readonly", values=list(SCANCODES), textvariable=self.v[f"{kind}_key"])
            cb.grid(row=r, column=2, padx=6)
            cb.bind("<<ComboboxSelected>>", lambda _e: self.sync_cfg())
            sp = ttk.Spinbox(f, from_=0.2, to=5.0, increment=0.1, width=5, textvariable=self.v[f"{kind}_cd"],
                             command=self.sync_cfg)
            sp.grid(row=r, column=3, padx=6)
            sp.bind("<KeyRelease>", lambda _e: self.sync_cfg())

    def menu_auto(self, f):
        for r, key in enumerate(("focus", "hud", "auto_start", "topmost")):
            self.check(f, key, T(f"menus.auto.{key}"), r)
        ttk.Label(f, text=T("menus.auto.monitor")).grid(row=4, column=0, sticky="w", padx=4, pady=6)
        mcb = ttk.Combobox(f, width=28, state="readonly", textvariable=self.v["monitor"],
                           values=[T("menus.auto.monitor_auto"), "1", "2", "3", "4"])
        mcb.grid(row=4, column=1, sticky="w", padx=8)
        mcb.bind("<<ComboboxSelected>>", lambda _e: self.sync_cfg())
        ttk.Label(f, text=T("menus.auto.tecla")).grid(row=5, column=0, sticky="w", padx=4, pady=6)
        tcb = ttk.Combobox(f, width=7, state="readonly", textvariable=self.v["toggle"], values=list(FKEYS))
        tcb.grid(row=5, column=1, sticky="w", padx=8)
        tcb.bind("<<ComboboxSelected>>", lambda _e: self.sync_cfg())

    def menu_perf(self, f):
        self.spin(f, 0, T("menus.perf.poll"), "poll", 5, 100, 5)
        self.spin(f, 1, T("menus.perf.idle"), "idle", 50, 1000, 50)
        self.spin(f, 2, T("menus.perf.confirm"), "confirm", 1, 5, 1)
        ttk.Label(f, text=T("menus.perf.dica"), style="Suave.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w", padx=4, pady=(8, 0))

    def menu_hud(self, f):
        for r, key in enumerate(("ov", "ovlog", "float", "tray")):
            self.check(f, key, T(f"menus.hud.{key}"), r)
        ttk.Label(f, text=T("menus.hud.alpha")).grid(row=4, column=0, sticky="w", padx=4, pady=6)
        self.scale(f, 40, 100, 170, self.v["alpha"]).grid(row=4, column=1, padx=8)
        bt = ttk.Frame(f)
        bt.grid(row=5, column=0, columnspan=2, sticky="w", pady=(8, 2))
        ttk.Button(bt, text=T("menus.hud.recarregar"), command=self.reload_theme).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(bt, text=T("menus.hud.abrir_tema"), command=lambda: self.open_path(CONFIG_DIR)).grid(row=0, column=1)
        ttk.Label(f, text=T("menus.hud.nota"), style="Suave.TLabel", justify="left", wraplength=400).grid(
            row=6, column=0, columnspan=2, sticky="w", padx=4, pady=(6, 0))

    def menu_calib(self, f):
        for r, (k, cmd) in enumerate((("ajustar", self.detect), ("previa", self.preview), ("pasta", self.open_cal),
                                      ("restaurar", self.reset))):
            ttk.Button(f, text=T(f"menus.calib.{k}"), width=40, command=cmd).grid(row=r, column=0, pady=4, sticky="w")
        ttk.Label(f, text=T("menus.calib.nota"), style="Suave.TLabel").grid(row=4, column=0, sticky="w", pady=(8, 0))

    def menu_log(self, f):
        th = self.theme
        box = tk.Text(f, height=14, width=72, state="disabled", relief="flat", highlightthickness=1)
        box.configure(bg=th.c("campo"), fg=th.c("texto"), font=th.f("mono"), highlightbackground=th.c("borda_forte"),
                      insertbackground=th.c("dourado"), selectbackground=th.c("selecao"))
        sb = ttk.Scrollbar(f, command=box.yview)
        box.config(yscrollcommand=sb.set)
        box.grid(row=0, column=0)
        sb.grid(row=0, column=1, sticky="ns")
        ttk.Button(f, text=T("menus.log.limpar"), command=self.clear_log).grid(row=1, column=0, sticky="e", pady=(8, 0))
        self.logbox = box
        box.config(state="normal")
        box.insert("end", "\n".join(self.log_lines) + ("\n" if self.log_lines else ""))
        box.see("end")
        box.config(state="disabled")

    def menu_sys(self, f):
        ttk.Label(f, text=T("menus.sys.versao", versao=__version__), style="Subtitulo.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", padx=4, pady=(0, 6))
        ttk.Button(f, text=T("menus.sys.verificar"), command=self.check_updates).grid(
            row=1, column=0, columnspan=2, sticky="w", padx=4, pady=4)
        self.check(f, "upd_auto", T("menus.sys.auto_update"), 2)
        ttk.Label(f, text=T("menus.sys.fonte"), justify="left").grid(row=3, column=0, sticky="w", padx=4, pady=6)
        e = ttk.Entry(f, width=46, textvariable=self.v["upd_src"])
        e.grid(row=3, column=1, padx=8)
        e.bind("<FocusOut>", lambda _e: self.save_upd())
        e.bind("<Return>", lambda _e: self.save_upd())
        bt = ttk.Frame(f)
        bt.grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Button(bt, text=T("menus.sys.reiniciar"), command=self.restart_app).grid(row=0, column=0, padx=(4, 8))
        ttk.Button(bt, text=T("menus.sys.abrir_pasta"), command=lambda: self.open_path(HOME)).grid(row=0, column=1)

    # ---------------------------------------------------------------- tema
    def reload_theme(self):
        self.theme.load()
        self.reapply_theme()

    def reapply_theme(self):
        th = self.theme
        apply_ttk(self.root, th)
        restyle_tree(self.root, th)
        self.overlay.restyle(force=True) if self.overlay.win is not None else None
        self.draw_meter("life", self.bot.state["life"])
        self.draw_meter("mana", self.bot.state["mana"])
        self.update_toggle_button()
        self.bot.log("Tema recarregado.")

    # ---------------------------------------------------------------- ações
    def update_toggle_button(self):
        if self.bot.armed:
            self.btn.config(text=T("principal.desligar"), style="Desligar.TButton")
        else:
            self.btn.config(text=T("principal.ligar"), style="Ligar.TButton")

    def set_armed(self, on):
        self.bot.armed = on
        self.update_toggle_button()
        self.bot.log("Robô LIGADO" if on else "Robô DESLIGADO")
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

    def open_path(self, path):
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception as e:
            self.bot.log(f"Não consegui abrir a pasta: {e}")

    def open_cal(self):
        d = profile_dir(self.bot.profile_key) if self.bot.profile_key else CAL_DIR
        self.open_path(d if os.path.isdir(d) else CAL_DIR)

    def preview(self):
        th = self.theme
        try:
            with mss.mss() as s:
                idx = self.bot.state["monitor"]
                mon = s.monitors[idx if idx < len(s.monitors) else 1]
                left, top, W, H = client_rect(self.bot.hwnd, mon)
                y0 = int(H * 0.65)
                shot = s.grab({"left": left, "top": top + y0, "width": W, "height": H - y0})
                png = mss.tools.to_png(shot.rgb, shot.size)
            win = tk.Toplevel(self.root)
            win.configure(bg=th.c("painel"))
            win.title("Pré-visualização  (ciano = vida, verde = mana, amarelo = trecho do HUD)")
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
        title = T("atualizacao.titulo")
        if self.updater is None:
            messagebox.showinfo(title, "Atualização indisponível neste modo (execução de desenvolvimento).")
            return
        src = (self.v["upd_src"].get() or load_update_cfg().get("update_source", "")).strip()
        if not src:
            messagebox.showinfo(title, T("atualizacao.sem_fonte"))
            return
        self.save_upd()
        self.bot.log(T("atualizacao.procurando"))

        def worker():
            try:
                self.upd_q.put(("plan", self.updater.plan(src)))
            except Exception as e:
                self.upd_q.put(("err", self.updater.explain(e, src)))

        threading.Thread(target=worker, daemon=True).start()

    def handle_update_result(self, kind, payload):
        title = T("atualizacao.titulo")
        if kind == "err":
            self.bot.log(f"Falha ao procurar atualização: {payload}")
            messagebox.showwarning(title, T("atualizacao.falha", erro=payload))
            return
        if kind == "applied":
            if payload is None:
                self.bot.log(T("atualizacao.instalando", nova=self._new_version))
                self.restart_app()
            else:
                self.bot.log(f"Erro ao instalar a atualização: {payload}")
                messagebox.showerror(title, T("atualizacao.falha_instalar", erro=payload))
            return
        plan = payload
        if not plan["newer"]:
            self.bot.log(T("atualizacao.ja_atualizado", versao=plan["local"]))
            messagebox.showinfo(title, T("atualizacao.ja_atualizado", versao=plan["local"]))
            return
        if not plan["api_ok"]:
            messagebox.showinfo(title, T("atualizacao.precisa_exe", nova=plan["remote"]))
            return
        if not messagebox.askyesno(T("atualizacao.titulo") + " disponível",
                                   T("atualizacao.disponivel", nova=plan["remote"], atual=plan["local"])):
            self.bot.log(T("atualizacao.adiada"))
            return
        self._new_version = plan["remote"]

        def worker():
            try:
                self.updater.apply(plan)
                self.upd_q.put(("applied", None))
            except Exception as e:
                self.upd_q.put(("applied", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def restart_app(self):
        """Fecha e abre de novo (o arquivo de entrada confere atualizações ao iniciar)."""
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
    def status_key(self):
        st, cfg, tz = self.bot.state, self.cfg, self.bot.toast
        if tz and tz["kind"] == "run" and time.time() < tz["until"]:
            return "ajustando"
        if not self.bot.armed:
            return "desligado"
        if not st["game_found"] and cfg["require_focus"]:
            return "sem_jogo"
        if not st["focused"]:
            return "aguardando"
        if not st["hud_ok"]:
            return "hud_perdido" if st["bad_for"] > 15 else "hud_oculto"
        if st["dead"]:
            return "morto"
        return "ativo"

    def status_info(self):
        """(texto longo, texto curto para o HUD, nome da cor no tema)"""
        d = raw("status." + self.status_key(), {"longo": "?", "curto": "?", "cor": "texto"})
        return d["longo"], d["curto"], d["cor"]

    def draw_meter(self, kind, pct):
        cv, lbl = self.meter[kind]
        th = self.theme
        W, H = self.mw, self.mh
        cv.delete("all")
        cv.configure(bg=th.c("campo"), highlightbackground=th.c("borda_forte"))
        cor = "vida" if kind == "life" else "mana"   # nomes das cores no tema.json
        fill = int((W - 2) * max(0.0, min(100.0, pct)) / 100.0)
        if fill > 0:
            cv.create_rectangle(1, 1, 1 + fill, H - 1, fill=th.c(cor), width=0)
            cv.create_rectangle(1, 1, 1 + fill, max(3, H // 5), fill=th.c(cor + "_brilho"), width=0)
        x = 1 + int((W - 2) * self.cfg[kind]["threshold"] / 100.0)
        cv.create_line(x, 0, x, H, fill=th.c("dourado_claro"), width=2)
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

    def refresh_main(self):
        st = self.bot.state
        self.draw_meter("life", st["life"])
        self.draw_meter("mana", st["mana"])
        long_, _short, color = self.status_info()
        c = self.theme.status_color(color)
        self.status.config(text=long_, foreground=c)
        self.dot_cv.itemconfig(self.dot_id, fill=c)
        n = self.bot.counts
        self.counter.config(text=T("principal.contador", vida=n["life"], mana=n["mana"]))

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
            period = 3 if (visible or toast_active) else (6 if overlay_want else 20)
            if self.tick % period == 0:
                self.bot.need_display = visible or floats_open or overlay_want or toast_active
                self.bot.idle_ms = self.cfg["idle_poll_ms"] if (visible or floats_open) else max(400, self.cfg["idle_poll_ms"])
                self.drain_log()
                if visible:
                    self.refresh_main()
                self.toast.update()
                if overlay_want or self.overlay.shown:
                    self.overlay.update()
                else:
                    self.overlay.hide()
                while not self.upd_q.empty():
                    self.handle_update_result(*self.upd_q.get_nowait())
                if self.tick % (period * 14) == 0 and self.theme.changed():   # tema editado: recarrega sozinho
                    self.reapply_theme()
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
