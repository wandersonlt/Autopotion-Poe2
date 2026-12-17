"""Configurações: valores padrão, leitura e gravação (config\\config.json) e fonte de atualização."""
import copy
import json
import os

from .paths import CFG_PATH, UPDATE_CFG_PATH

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


