"""
Launcher do Auto Potion PoE2 (é isto que vira o .exe).

A cada abertura ele:
  1. garante que existe uma cópia do programa em %APPDATA%\\PoE2AutoPotion\\app (vem embutida no .exe);
  2. procura uma versão mais nova em "update_source" (link do GitHub raw OU uma pasta do seu PC);
  3. se achar, PERGUNTA se você quer atualizar; se sim, valida (compila) e troca, guardando a anterior como .bak;
  4. roda o programa. Se uma atualização quebrar ao abrir, volta sozinho para a versão anterior.

A pasta do programa (PoE2AutoPotion) é criada AO LADO DO .exe: app\\ (script), config\\, calibracao\\,
logs\\, backups\\, update_config.json. Nada disso é apagado nas atualizações.
"""
import json
import os
import re
import runpy
import shutil
import sys
import time
import traceback
import urllib.request

LAUNCHER_API = 3  # sobe quando uma versão do script exigir um .exe novo (biblioteca nova)
APP_NAME = "PoE2AutoPotion"
SCRIPT_NAME = "poe2_autopotion_gui.py"
# Preencha antes de gerar o .exe (ou edite depois em update_config.json):
#   "https://raw.githubusercontent.com/SEU_USUARIO/SEU_REPO/main/"   ou   "C:\\PoE2AP\\updates"
DEFAULT_UPDATE_SOURCE = "https://raw.githubusercontent.com/wandersonlt/Autopotion-Poe2/main/"

LEGACY_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)


def pick_data_dir():
    """Pasta do programa: criada AO LADO DO .exe (cai para %APPDATA% se a pasta do .exe não for gravável)."""
    if getattr(sys, "frozen", False):
        cand = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), APP_NAME)
        try:
            os.makedirs(cand, exist_ok=True)
            t = os.path.join(cand, ".w")
            with open(t, "w"):
                pass
            os.remove(t)
            return cand
        except OSError:
            pass
    return LEGACY_DIR


DATA_DIR = pick_data_dir()
APP_DIR = os.path.join(DATA_DIR, "app")
CACHED = os.path.join(APP_DIR, SCRIPT_NAME)
BACKUP = CACHED + ".bak"
LOG = os.path.join(DATA_DIR, "logs", "launcher.log")
UPDATE_CFG = os.path.join(DATA_DIR, "update_config.json")


def _force_imports():
    """Nunca é chamada: serve só para o PyInstaller embutir tudo que o programa usa.
    Se uma atualização futura precisar de biblioteca nova, é preciso gerar o .exe de novo."""
    import base64, collections, copy, ctypes, ctypes.wintypes, datetime, functools, gc, glob, hashlib, itertools  # noqa
    import json, logging, math, pathlib, queue, random, re, shutil, ssl, struct, subprocess  # noqa
    import tempfile, threading, time, traceback, urllib.request, webbrowser, zlib  # noqa
    import tkinter, tkinter.font, tkinter.messagebox, tkinter.ttk  # noqa
    import mss, mss.tools, numpy  # noqa


def log(msg):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
        if os.path.getsize(LOG) > 200_000:  # mantém o log pequeno
            with open(LOG, "r", encoding="utf-8") as f:
                tail = f.read()[-50_000:]
            with open(LOG, "w", encoding="utf-8") as f:
                f.write(tail)
    except Exception:
        pass


def read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return None


def write_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def api_of(text):
    m = re.search(r"^LAUNCHER_API\s*=\s*(\d+)", text or "", re.M)
    return int(m.group(1)) if m else 1


def vstr(v):
    return ".".join(str(x) for x in v)


def ask_yes_no(title, text):
    try:
        import tkinter
        from tkinter import messagebox
        r = tkinter.Tk()
        r.withdraw()
        r.attributes("-topmost", True)
        ans = messagebox.askyesno(title, text, parent=r)
        r.destroy()
        return bool(ans)
    except Exception:
        return False


def show_info(title, text):
    try:
        import tkinter
        from tkinter import messagebox
        r = tkinter.Tk()
        r.withdraw()
        r.attributes("-topmost", True)
        messagebox.showinfo(title, text, parent=r)
        r.destroy()
    except Exception:
        pass


def version_of(text):
    m = re.search(r'^APP_VERSION\s*=\s*"([\d.]+)"', text or "", re.M)
    return tuple(int(x) for x in m.group(1).split(".")) if m else (0,)


def load_update_cfg():
    cfg = {"update_source": DEFAULT_UPDATE_SOURCE, "auto_update": True, "skip_version": ""}
    raw = read(UPDATE_CFG)
    if raw:
        try:
            cfg.update(json.loads(raw))
        except Exception:
            pass
    else:
        try:
            write_atomic(UPDATE_CFG, json.dumps(cfg, indent=2))
        except Exception:
            pass
    return cfg


def save_update_cfg(cfg):
    try:
        write_atomic(UPDATE_CFG, json.dumps(cfg, indent=2))
    except Exception:
        pass


def fetch_remote(source):
    """Baixa o script de um link http(s) ou lê de uma pasta local."""
    source = source.strip()
    if source.lower().startswith("http"):
        url = source.rstrip("/") + "/" + SCRIPT_NAME
        req = urllib.request.Request(url, headers={"User-Agent": APP_NAME, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.read().decode("utf-8")
    return read(os.path.join(source, SCRIPT_NAME))


def bundled_dir():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def bundled_path():
    return os.path.join(bundled_dir(), SCRIPT_NAME)


def pkg_version(folder):
    t = read(os.path.join(folder, "version.py"))
    m = re.search(r'__version__\s*=\s*"([\d.]+)"', t or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else (0,)


def install_bundled_pkg():
    """Copia a pasta poe2ap embutida no .exe (para a 1ª execução funcionar mesmo sem internet)."""
    src, dst = os.path.join(bundled_dir(), "poe2ap"), os.path.join(APP_DIR, "poe2ap")
    if not os.path.isdir(src):
        return
    if os.path.isdir(dst) and pkg_version(src) <= pkg_version(dst):
        return
    if os.path.isdir(dst):
        shutil.rmtree(dst + ".prev", ignore_errors=True)
        os.replace(dst, dst + ".prev")
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    log(f"Pacote embutido instalado: {'.'.join(map(str, pkg_version(dst)))}")


def migrate_legacy():
    """Primeira vez com a pasta ao lado do .exe: traz a fonte de atualização e o programa da pasta antiga."""
    if DATA_DIR == LEGACY_DIR or not os.path.isdir(LEGACY_DIR):
        return
    try:
        src_cfg = os.path.join(LEGACY_DIR, "update_config.json")
        if os.path.isfile(src_cfg) and not os.path.exists(UPDATE_CFG):
            shutil.copyfile(src_cfg, UPDATE_CFG)
        src_app = os.path.join(LEGACY_DIR, "app")
        if os.path.isdir(src_app) and not os.path.exists(APP_DIR):
            shutil.copytree(src_app, APP_DIR)
        log(f"Dados migrados de {LEGACY_DIR} para {DATA_DIR}")
    except Exception as e:
        log(f"Falha ao migrar dados antigos: {e}")


def prepare():
    """Deixa a melhor versão disponível em CACHED. Retorna a versão baixada agora (ou None)."""
    os.makedirs(APP_DIR, exist_ok=True)
    migrate_legacy()
    bundled, cached = read(bundled_path()), read(CACHED)
    if bundled and (not cached or version_of(bundled) > version_of(cached)):
        if cached:
            write_atomic(BACKUP, cached)
        write_atomic(CACHED, bundled)
        cached = bundled
        log(f"Versão embutida instalada: {'.'.join(map(str, version_of(bundled)))}")

    try:
        install_bundled_pkg()
    except Exception as e:
        log(f"Falha ao instalar o pacote embutido: {e}")
    cfg = load_update_cfg()
    src = (cfg.get("update_source") or "").strip()
    if not (src and cfg.get("auto_update", True)):
        return None
    try:
        remote = fetch_remote(src)
        if not remote:
            return None
        rv, lv = version_of(remote), version_of(cached)
        if rv <= lv or vstr(rv) == cfg.get("skip_version"):
            return None
        if api_of(remote) > LAUNCHER_API:
            log(f"Versão {vstr(rv)} exige um .exe novo (build_exe.bat); não instalada.")
            show_info("Atualização disponível",
                      f"A versão {vstr(rv)} precisa de um executável novo.\n"
                      "Rode o build_exe.bat de novo e substitua o .exe.")
            return None
        compile(remote, SCRIPT_NAME, "exec")  # valida a sintaxe antes de oferecer
        if not ask_yes_no("Atualização disponível",
                          f"Nova versão {vstr(rv)} disponível (atual {vstr(lv)}).\n\n"
                          "Baixar e instalar agora?"):
            log(f"Atualização para {vstr(rv)} adiada pelo usuário.")
            return None
        if cached:
            write_atomic(BACKUP, cached)
        write_atomic(CACHED, remote)
        log(f"Atualizado para {vstr(rv)}")
        return vstr(rv)
    except Exception as e:
        log(f"Falha ao checar atualização (segue com a versão atual): {e}")
        return None


def show_error(text):
    try:
        import tkinter
        from tkinter import messagebox
        r = tkinter.Tk()
        r.withdraw()
        messagebox.showerror("Auto Potion PoE2", text)
    except Exception:
        pass


def run_app(updated_to):
    os.environ["POE2AP_DATA"] = DATA_DIR
    os.environ["POE2AP_LAUNCHER_API"] = str(LAUNCHER_API)
    try:
        runpy.run_path(CACHED, run_name="__main__")
        return
    except SystemExit:
        return
    except BaseException:
        err = traceback.format_exc()
        log("Erro ao abrir:\n" + err)
    # a atualização recém-baixada quebrou? volta para a anterior e não tenta essa versão de novo
    if updated_to and os.path.exists(BACKUP):
        cfg = load_update_cfg()
        cfg["skip_version"] = updated_to
        save_update_cfg(cfg)
        shutil.copyfile(BACKUP, CACHED)
        log(f"Voltei para a versão anterior (a {updated_to} deu erro).")
        try:
            runpy.run_path(CACHED, run_name="__main__")
            return
        except SystemExit:
            return
        except BaseException:
            log("Erro também na versão anterior:\n" + traceback.format_exc())
    show_error(f"O programa não conseguiu abrir.\nVeja o log em:\n{LOG}")


def main():
    updated = None
    try:
        updated = prepare()
    except Exception:
        log("Erro no prepare:\n" + traceback.format_exc())
    run_app(updated)


if __name__ == "__main__":
    main()
