"""Tema visual: lê tema.json (padrão) + config\tema.json (suas mudanças) e aplica nas janelas.
Mudou o arquivo? O programa recarrega sozinho em poucos segundos."""
import copy
import json
import os
import tkinter as tk
from tkinter import ttk

from .paths import CONFIG_DIR, PKG_DIR

DEFAULT_PATH = os.path.join(PKG_DIR, "tema.json")
USER_PATH = os.path.join(CONFIG_DIR, "tema.json")

# estados do programa -> nome de cor do tema
STATUS_COLORS = {"ativo": "ativo", "aviso": "aviso", "erro": "erro", "info": "info", "desligado": "desligado"}


def _merge(base, extra):
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


class Theme:
    def __init__(self):
        self.data = {}
        self._stamp = None
        self.load()

    def _stat(self):
        out = []
        for p in (DEFAULT_PATH, USER_PATH):
            try:
                out.append(os.path.getmtime(p))
            except OSError:
                out.append(0)
        return tuple(out)

    def load(self):
        self.data = _merge(copy.deepcopy(_read(DEFAULT_PATH)), _read(USER_PATH))
        self._stamp = self._stat()

    def changed(self):
        """True (e já recarrega) se algum dos arquivos de tema mudou."""
        st = self._stat()
        if st != self._stamp:
            self.load()
            return True
        return False

    # --- acesso
    def c(self, name, default="#ff00ff"):
        """Cor pelo nome; aceita também um #hex direto."""
        if isinstance(name, str) and name.startswith("#"):
            return name
        return self.data.get("cores", {}).get(name, default)

    def f(self, name):
        v = self.data.get("fontes", {}).get(name, ["Segoe UI", 10])
        return tuple(v)

    def get(self, dotted, default=None):
        cur = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def pair(self, dotted):
        v = self.get(dotted, ["aviso", "fundo"])
        return self.c(v[0]), self.c(v[1])

    def status_color(self, key):
        return self.c(STATUS_COLORS.get(key, "texto"))


def apply_ttk(root, th):
    """Estilos dos widgets ttk (botões, campos, quadros...) no visual bronze/obsidiana."""
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except tk.TclError:
        pass
    c, f = th.c, th.f
    root.configure(bg=c("fundo"))
    st.configure(".", background=c("painel"), foreground=c("texto"), font=f("texto"), bordercolor=c("borda"),
                 lightcolor=c("borda"), darkcolor=c("borda"), troughcolor=c("campo"), focuscolor=c("borda_forte"),
                 selectbackground=c("selecao"), selectforeground=c("dourado_claro"), insertcolor=c("dourado"))
    st.configure("TFrame", background=c("painel"))
    st.configure("Alt.TFrame", background=c("painel_alt"))
    st.configure("TLabel", background=c("painel"), foreground=c("texto"))
    st.configure("Titulo.TLabel", font=f("titulo"), foreground=c("titulo"))
    st.configure("Subtitulo.TLabel", font=f("subtitulo"), foreground=c("dourado"))
    st.configure("MenuTitulo.TLabel", font=(f("titulo")[0], 14, "bold"), foreground=c("titulo"))
    st.configure("Suave.TLabel", font=f("pequena"), foreground=c("texto_suave"))
    st.configure("Status.TLabel", font=f("status"))
    st.configure("TLabelframe", background=c("painel"), bordercolor=c("borda_forte"), relief="solid", borderwidth=1)
    st.configure("TLabelframe.Label", background=c("painel"), foreground=c("dourado"), font=f("secao"))
    st.configure("TButton", background=c("botao"), foreground=c("dourado_claro"), bordercolor=c("borda_forte"),
                 font=f("botao"), padding=(10, 5), relief="flat", focusthickness=1)
    st.map("TButton", background=[("pressed", c("botao_pressionado")), ("active", c("botao_hover"))],
           foreground=[("disabled", c("texto_suave"))])
    for nome, base, hover in (("Ligar", "botao_ligar", "botao_ligar_hover"),
                              ("Desligar", "botao_desligar", "botao_desligar_hover")):
        st.configure(f"{nome}.TButton", background=c(base), foreground=c("dourado_claro"), font=f("botao_grande"),
                     padding=(10, 12), bordercolor=c("dourado"))
        st.map(f"{nome}.TButton", background=[("pressed", c(base)), ("active", c(hover))])
    st.configure("TCheckbutton", background=c("painel"), foreground=c("texto"), indicatorbackground=c("campo"),
                 indicatorforeground=c("dourado_claro"), bordercolor=c("borda_forte"))
    st.map("TCheckbutton", background=[("active", c("painel_alt"))], foreground=[("active", c("dourado_claro"))],
           indicatorbackground=[("selected", c("selecao"))])
    for cls in ("TEntry", "TSpinbox", "TCombobox"):
        st.configure(cls, fieldbackground=c("campo"), foreground=c("texto"), background=c("botao"),
                     arrowcolor=c("dourado"), bordercolor=c("borda_forte"), insertcolor=c("dourado"), padding=3)
        st.map(cls, fieldbackground=[("readonly", c("campo")), ("disabled", c("painel"))],
               foreground=[("readonly", c("texto"))], selectbackground=[("readonly", c("campo"))],
               selectforeground=[("readonly", c("texto"))])
    st.configure("Horizontal.TScale", background=c("dourado"), troughcolor=c("campo"), bordercolor=c("borda_forte"),
                 lightcolor=c("dourado"), darkcolor=c("borda_forte"))
    st.map("Horizontal.TScale", background=[("active", c("dourado_claro"))])
    st.configure("TScrollbar", background=c("botao"), troughcolor=c("campo"), arrowcolor=c("dourado"),
                 bordercolor=c("borda"))
    # listas suspensas dos combobox
    root.option_add("*TCombobox*Listbox.background", c("campo"))
    root.option_add("*TCombobox*Listbox.foreground", c("texto"))
    root.option_add("*TCombobox*Listbox.selectBackground", c("selecao"))
    root.option_add("*TCombobox*Listbox.selectForeground", c("dourado_claro"))
    root.option_add("*TCombobox*Listbox.font", f("texto"))
    return st


def restyle_tree(w, th):
    """Recolore widgets tk (não-ttk) já criados: quadros, escalas, textos, medidores."""
    cls = w.winfo_class()
    tag = getattr(w, "_tema", None)
    if tag == "ignorar":
        return
    c = th.c
    try:
        if tag == "linha":
            w.configure(bg=c("borda_forte"))
        elif cls == "Tk":
            w.configure(bg=c("fundo"))
        elif cls in ("Toplevel", "Frame"):
            w.configure(bg=c("painel"))
        elif cls == "Scale":
            style_scale(w, th)
        elif cls == "Text":
            w.configure(bg=c("campo"), fg=c("texto"), insertbackground=c("dourado"), selectbackground=c("selecao"),
                        font=th.f("mono"))
        elif cls == "Canvas":
            w.configure(bg=c("painel" if tag == "ponto" else "campo"), highlightbackground=c("borda_forte"))
        elif cls == "Label":
            w.configure(bg=c("painel"), fg=c("texto"))
    except tk.TclError:
        pass
    for ch in w.winfo_children():
        restyle_tree(ch, th)


def style_scale(w, th):
    c = th.c
    w.configure(bg=c("painel"), fg=c("texto"), troughcolor=c("campo"), activebackground=c("dourado"),
                highlightthickness=0, bd=0, sliderrelief="flat", font=th.f("pequena"))
