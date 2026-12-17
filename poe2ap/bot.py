"""O "robô": thread de fundo que lê a tela, reconhece o HUD, se ajusta sozinha e aperta as teclas de poção."""
import copy
import ctypes
import queue
import threading
import time

import mss

from .textos import T
from .vision import (box_in_frame, capture_templates, client_rect, corr, detect_both, fill_rows, grab_rect,
                     load_profile, load_templates, patch_vec, save_profile)
from .winapi import find_game_hwnd, tap_key, window_center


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
                self.set_toast("fail", T("avisos.nao_achei"), 7)
                self.log("Ajuste: orbes não encontrados.")
            return False
        if mode == "probe" and self.same_geometry(first, W, H):
            return False  # a geometria está certa: a falha é outra coisa (janela por cima etc.)
        self.set_toast("run", T("avisos.ajustando"), 30)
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
            self.set_toast("fail", T("avisos.instavel"), 7)
            self.log("Ajuste: leitura instável; vou tentar de novo se necessário.")
            return False
        self.apply_geometry(samples[-1][0], samples[-1][1])
        got = samples[-1][0]
        self.refine = not (got["life"]["exact"] and got["mana"]["exact"])
        if self.refine:
            self.log("Dica: com vida e mana cheias o ajuste fica ainda mais preciso (refino automático).")
        self.set_toast("done", T("avisos.concluido"), 4)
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


