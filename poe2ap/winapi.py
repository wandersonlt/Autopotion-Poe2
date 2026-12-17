"""Funções do Windows (ctypes): teclas, janelas do jogo, DPI, memória e janelas "click-through"."""
import ctypes
import gc
import time
from ctypes import wintypes

SCANCODES = {"1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06}
FKEYS = {f"F{i}": 0x6F + i for i in range(5, 13)}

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


def make_click_through(win):
    """Janela que não rouba clique nem foco (HUD e avisos sobre o jogo)."""
    try:
        u = ctypes.windll.user32
        wid = win.winfo_id()
        h = u.GetParent(wid) or wid
        ex = u.GetWindowLongW(h, -20)
        u.SetWindowLongW(h, -20, ex | 0x80000 | 0x20 | 0x80 | 0x08000000)
    except Exception:
        pass


