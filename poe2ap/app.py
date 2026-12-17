"""Início do programa: instância única, pastas, migração e janela principal."""
import ctypes
import os
import time
import tkinter as tk
from tkinter import messagebox

from .paths import backup_config, ensure_readme, migrate_legacy
from .ui import App
from .winapi import enable_dpi_awareness, setup_winapi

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


def main(updater=None):
    """updater: objeto do arquivo de entrada com plan()/apply()/explain() (None em modo de desenvolvimento)."""
    global _MUTEX
    enable_dpi_awareness()
    setup_winapi()
    ensure_readme()
    migrate_legacy()
    backup_config()
    _MUTEX = acquire_single_instance(8.0 if os.environ.get("POE2AP_RESTART") else 0.0)
    if _MUTEX is None:
        r = tk.Tk()
        r.withdraw()
        messagebox.showwarning("Auto Potion PoE2", "O programa já está aberto.")
        return
    root = tk.Tk()
    App(root, updater)
    root.mainloop()
