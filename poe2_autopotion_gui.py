"""
Auto Potion PoE2 - arquivo de ENTRADA (pequeno e estável).

O programa de verdade fica na pasta poe2ap\\ (vários arquivos: lógica, interface, tema.json, textos.json...).
Este arquivo, a cada abertura:
  1) garante que a pasta poe2ap\\ existe (baixa tudo na primeira vez);
  2) procura atualizações no manifest.json da fonte configurada, PEDE CONFIRMAÇÃO e baixa só o que mudou;
  3) abre o programa. Se uma atualização quebrar, volta sozinho para a versão anterior.
O .exe antigo continua atualizando ESTE arquivo pelo mecanismo antigo (APP_VERSION abaixo).
"""
APP_VERSION = "2.0.0"
LAUNCHER_API = 1  # versão mínima do .exe/launcher exigida (1 = qualquer .exe já gerado)

import hashlib
import json
import os
import re
import shutil
import sys
import time
import traceback
import urllib.error
import urllib.request
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "poe2ap")            # pacote em uso
PREV = os.path.join(HERE, "poe2ap.prev")      # versão anterior (para voltar se algo quebrar)
STAGE = os.path.join(HERE, "poe2ap.new")      # área de preparo da atualização
LAUNCHER_DIR = os.environ.get("POE2AP_DATA") or HERE
RUNNING_API = int(os.environ.get("POE2AP_LAUNCHER_API", "1"))
DEV = not os.environ.get("POE2AP_DATA") and not getattr(sys, "frozen", False)  # rodando direto do código-fonte
os.environ.setdefault("POE2AP_APPDIR", HERE)
TEXT_EXT = (".py", ".json", ".txt", ".md")


# ---------------------------------------------------------------- utilidades
def _log(msg):
    try:
        p = os.path.join(HERE, "entrada.log")
        if os.path.exists(p) and os.path.getsize(p) > 100_000:
            os.replace(p, p + ".1")
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
    except OSError:
        pass


def _update_cfg():
    cfg = {"update_source": "", "auto_update": True}
    try:
        with open(os.path.join(LAUNCHER_DIR, "update_config.json"), "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def _sha(rel, data):
    if rel.endswith(TEXT_EXT):                   # igual em Windows/Linux (CRLF x LF)
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def _tuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def local_version():
    try:
        with open(os.path.join(PKG, "version.py"), "r", encoding="utf-8") as f:
            m = re.search(r'__version__\s*=\s*"([\d.]+)"', f.read())
        return m.group(1) if m else "0"
    except OSError:
        return "0"


def _fetch_one(source, rel):
    if source.lower().startswith("http"):
        req = urllib.request.Request(source.rstrip("/") + "/" + rel,
                                     headers={"User-Agent": "PoE2AutoPotion", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read()
    with open(os.path.join(source, *rel.split("/")), "rb") as f:
        return f.read()


def _sources(source):
    src = source.strip()
    out = [src]
    m = re.search(r"/(main|master)/?$", src)
    if src.lower().startswith("http") and m:  # main <-> master
        out.append(src[:m.start()] + "/" + ("master" if m.group(1) == "main" else "main") + "/")
    return out


def _fetch(source, rel):
    last = None
    for s in _sources(source):
        try:
            return _fetch_one(s, rel)
        except Exception as e:
            last = e
    raise last


def explain(e, src):
    if isinstance(e, urllib.error.HTTPError) and e.code == 404:
        return ("Erro 404: não encontrei o arquivo da atualização em\n" + src + "\n\nCausas mais comuns:\n"
                "- o repositório do GitHub está PRIVADO (precisa ser público)\n"
                "- manifest.json ou a pasta poe2ap não estão na raiz do repositório\n"
                "- usuário ou nome do repositório diferente no link")
    if isinstance(e, urllib.error.URLError):
        return f"Sem conexão com a internet, ou o endereço é inválido.\n{e.reason}"
    if isinstance(e, FileNotFoundError):
        return f"Não achei o arquivo na pasta:\n{src}\n({e.filename})"
    return str(e)


# ---------------------------------------------------------------- atualização por manifesto
def _local_ok(rel, expected):
    p = os.path.join(HERE, *rel.split("/"))
    try:
        with open(p, "rb") as f:
            return _sha(rel, f.read()) == expected
    except OSError:
        return False


def plan(source):
    """Compara o manifest.json da fonte com o que está instalado. Não altera nada."""
    m = json.loads(_fetch(source, "manifest.json").decode("utf-8"))
    files = m["files"]
    changed = [rel for rel, h in files.items() if not _local_ok(rel, h)]
    local, remote = local_version(), str(m["version"])
    newer = _tuple(remote) > _tuple(local) or (_tuple(remote) == _tuple(local) and bool(changed))
    return {"local": local, "remote": remote, "newer": newer, "files": changed, "manifest": m,
            "api_ok": int(m.get("min_api", 1)) <= RUNNING_API, "source": source}


def apply(p):
    """Baixa só os arquivos que mudaram, confere (hash + sintaxe) e troca a pasta de uma vez."""
    src, m = p["source"], p["manifest"]
    shutil.rmtree(STAGE, ignore_errors=True)
    if os.path.isdir(PKG):
        shutil.copytree(PKG, STAGE, ignore=shutil.ignore_patterns("__pycache__"))   # base = versão atual
    else:
        os.makedirs(STAGE)
    for rel in p["files"]:
        data = _fetch(src, rel)
        if _sha(rel, data) != m["files"][rel]:
            raise RuntimeError(f"Arquivo não confere com o manifest.json: {rel}\n"
                               "(suba os arquivos e o manifest.json juntos, rodando gerar_manifest.py antes)")
        if rel.endswith(".py"):
            compile(data, rel, "exec")
        dst = os.path.join(STAGE, *rel.split("/")[1:])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(data)
    wanted = {os.path.normpath(os.path.join(HERE, *rel.split("/"))) for rel in m["files"]}
    for dp, dn, fn in os.walk(STAGE):        # remove o que saiu do pacote
        dn[:] = [d for d in dn if d != "__pycache__"]
        for f in fn:
            full = os.path.join(dp, f)
            if os.path.normpath(os.path.join(HERE, "poe2ap", os.path.relpath(full, STAGE))) not in wanted:
                os.remove(full)
    for rel, h in m["files"].items():        # confere tudo antes de trocar
        if not os.path.exists(os.path.join(STAGE, *rel.split("/")[1:])):
            raise RuntimeError(f"Faltou o arquivo: {rel}")
    shutil.rmtree(PREV, ignore_errors=True)
    for attempt in range(4):                 # antivírus às vezes segura a pasta por um instante
        try:
            if os.path.isdir(PKG):
                os.replace(PKG, PREV)
            os.replace(STAGE, PKG)
            break
        except OSError:
            if attempt == 3:
                raise
            time.sleep(0.5)
    _log(f"Pacote atualizado: {p['local']} -> {p['remote']} ({len(p['files'])} arquivo(s))")


def rollback():
    """Volta para a versão anterior do pacote (se existir)."""
    if not os.path.isdir(PREV):
        return False
    shutil.rmtree(PKG, ignore_errors=True)
    os.replace(PREV, PKG)
    _log("Voltei para a versão anterior do pacote.")
    return True


# ---------------------------------------------------------------- diálogos simples
def _dialog(kind, title, text):
    try:
        import tkinter
        from tkinter import messagebox
        r = tkinter.Tk()
        r.withdraw()
        r.attributes("-topmost", True)
        fn = {"yesno": messagebox.askyesno, "info": messagebox.showinfo, "error": messagebox.showerror}[kind]
        ans = fn(title, text, parent=r)
        r.destroy()
        return bool(ans)
    except Exception:
        return False


def _fatal(text):
    _log("ERRO: " + text.replace("\n", " | "))
    _dialog("error", "Auto Potion PoE2", text)


# ---------------------------------------------------------------- início
def _start():
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import poe2ap.app as appmod
    appmod.main(updater=None if DEV else SimpleNamespace(plan=plan, apply=apply, explain=explain))


def main():
    updated = False
    cfg = _update_cfg()
    src = (cfg.get("update_source") or "").strip()
    if not DEV:
        installed = os.path.exists(os.path.join(PKG, "app.py"))
        try:
            if not installed:
                if not src:
                    return _fatal("Pacote do programa não encontrado e a fonte de atualização não está configurada.")
                p = plan(src)
                apply(p)
                updated = True
            elif src and cfg.get("auto_update", True):
                p = plan(src)
                if p["newer"]:
                    if not p["api_ok"]:
                        _dialog("info", "Atualização disponível",
                                f"A versão {p['remote']} precisa de um executável novo.\n"
                                "Rode o build_exe.bat de novo e substitua o .exe.")
                    elif _dialog("yesno", "Atualização disponível",
                                 f"Nova versão {p['remote']} disponível (atual {p['local']}).\n\n"
                                 "Baixar e instalar agora?"):
                        apply(p)
                        updated = True
        except Exception as e:
            _log("Falha ao atualizar: " + explain(e, src))
            if not os.path.exists(os.path.join(PKG, "app.py")):
                return _fatal("Não consegui baixar o programa:\n" + explain(e, src))
    try:
        _start()
    except Exception:
        _log("Erro ao abrir:\n" + traceback.format_exc())
        for k in [k for k in sys.modules if k == "poe2ap" or k.startswith("poe2ap.")]:
            del sys.modules[k]
        if updated and rollback():
            try:
                _start()
                return
            except Exception:
                _log("Erro também na versão anterior:\n" + traceback.format_exc())
        _fatal("O programa não conseguiu abrir.\nVeja o arquivo entrada.log na pasta do programa.")


if __name__ == "__main__":
    main()
