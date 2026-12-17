"""Pastas e arquivos do programa: tudo fica numa pasta criada AO LADO DO .exe na primeira execução."""
import os
import shutil
import sys
import time

PKG_DIR = os.path.dirname(os.path.abspath(__file__))   # ...\\app\\poe2ap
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
    here = ENTRY_DIR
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
ENTRY_DIR = os.environ.get("POE2AP_APPDIR") or os.path.dirname(PKG_DIR)

README = """PoE2 Auto Potion - pasta do programa
====================================
Esta pasta foi criada automaticamente na primeira execução, ao lado do .exe.

config\\config.json     suas configurações (poções, teclas, HUD...)
config\\tema.json       (opcional) suas cores/fontes/formato da HUD; só coloque as chaves que quiser mudar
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
             os.path.join(ENTRY_DIR, "config.json")]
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


