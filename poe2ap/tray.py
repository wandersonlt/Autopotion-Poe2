"""Ícone na bandeja do sistema usando só ctypes (sem bibliotecas externas)."""
import ctypes
import threading
from ctypes import wintypes


class WinTray:
    """Ícone na bandeja sem bibliotecas externas (Shell_NotifyIconW + janela oculta numa thread)."""
    WM_CB = 0x0401

    def __init__(self, on_cmd, is_armed):
        self.on_cmd, self.is_armed = on_cmd, is_armed
        self.hwnd = None
        self.hicon = None
        self.ready = threading.Event()
        self.ok = False
        self.thread = None
        self.tip = "Auto Potion PoE2"
        self.taskbar_msg = 0

    # --- estruturas / API (criadas sob demanda: só existem no Windows)
    def _api(self):
        u, sh, gd, k = ctypes.windll.user32, ctypes.windll.shell32, ctypes.windll.gdi32, ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t
        self.WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", self.WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        class GUID(ctypes.Structure):
            _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

        class NID(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint32), ("hWnd", wintypes.HWND), ("uID", ctypes.c_uint32),
                        ("uFlags", ctypes.c_uint32), ("uCallbackMessage", ctypes.c_uint32), ("hIcon", wintypes.HICON),
                        ("szTip", ctypes.c_wchar * 128), ("dwState", ctypes.c_uint32), ("dwStateMask", ctypes.c_uint32),
                        ("szInfo", ctypes.c_wchar * 256), ("uTimeout", ctypes.c_uint32),
                        ("szInfoTitle", ctypes.c_wchar * 64), ("dwInfoFlags", ctypes.c_uint32), ("guidItem", GUID),
                        ("hBalloonIcon", wintypes.HICON)]

        class ICONINFO(ctypes.Structure):
            _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD), ("yHotspot", wintypes.DWORD),
                        ("hbmMask", wintypes.HBITMAP), ("hbmColor", wintypes.HBITMAP)]

        self.WNDCLASSW, self.NID, self.ICONINFO = WNDCLASSW, NID, ICONINFO
        W = wintypes
        u.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        u.RegisterClassW.restype = W.ATOM
        u.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID]
        u.CreateWindowExW.restype = W.HWND
        u.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
        u.GetMessageW.restype = ctypes.c_int
        u.TranslateMessage.argtypes = [ctypes.POINTER(W.MSG)]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
        u.DispatchMessageW.restype = LRESULT
        u.DestroyWindow.argtypes = [W.HWND]
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u.CreatePopupMenu.restype = W.HMENU
        u.AppendMenuW.argtypes = [W.HMENU, W.UINT, ctypes.c_size_t, W.LPCWSTR]
        u.TrackPopupMenu.argtypes = [W.HMENU, W.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.HWND, ctypes.c_void_p]
        u.TrackPopupMenu.restype = ctypes.c_int
        u.DestroyMenu.argtypes = [W.HMENU]
        u.GetCursorPos.argtypes = [ctypes.POINTER(W.POINT)]
        u.SetForegroundWindow.argtypes = [W.HWND]
        u.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
        u.CreateIconIndirect.restype = W.HICON
        u.DestroyIcon.argtypes = [W.HICON]
        sh.Shell_NotifyIconW.argtypes = [W.DWORD, ctypes.POINTER(NID)]
        sh.Shell_NotifyIconW.restype = W.BOOL
        gd.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, W.UINT, W.UINT, ctypes.c_void_p]
        gd.CreateBitmap.restype = W.HBITMAP
        gd.DeleteObject.argtypes = [W.HGDIOBJ]
        k.GetModuleHandleW.argtypes = [W.LPCWSTR]
        k.GetModuleHandleW.restype = W.HINSTANCE
        return u, sh, gd, k

    def _icon(self, armed):
        """Bolinha verde (ligado) ou cinza (desligado) 32x32 com borda branca."""
        u, sh, gd, k = self.api
        size, c, R = 32, 15.5, 14.0
        col = (67, 160, 71) if armed else (158, 158, 158)
        pix = bytearray(size * size * 4)
        for y in range(size):
            for x in range(size):
                d = ((x - c) ** 2 + (y - c) ** 2) ** 0.5
                i = (y * size + x) * 4
                if d <= R - 2.5:
                    pix[i:i + 4] = bytes((col[2], col[1], col[0], 255))
                elif d <= R:
                    pix[i:i + 4] = b"\xff\xff\xff\xff"
        buf = (ctypes.c_ubyte * len(pix)).from_buffer(pix)
        color = gd.CreateBitmap(size, size, 1, 32, buf)
        mask = gd.CreateBitmap(size, size, 1, 1, None)
        info = self.ICONINFO(True, 0, 0, mask, color)
        h = u.CreateIconIndirect(ctypes.byref(info))
        gd.DeleteObject(color)
        gd.DeleteObject(mask)
        return h

    def _nid(self):
        nid = self.NID()
        nid.cbSize = ctypes.sizeof(self.NID)
        nid.hWnd, nid.uID, nid.uFlags = self.hwnd, 1, 0x7  # MESSAGE | ICON | TIP
        nid.uCallbackMessage, nid.hIcon, nid.szTip = self.WM_CB, self.hicon, self.tip[:127]
        return nid

    def _notify(self, op):
        return self.api[1].Shell_NotifyIconW(op, ctypes.byref(self._nid()))

    def _menu(self, hwnd):
        u = self.api[0]
        m = u.CreatePopupMenu()
        u.AppendMenuW(m, 0, 1, "Abrir")
        u.AppendMenuW(m, 0, 2, "Desligar bot" if self.is_armed() else "Ligar bot")
        u.AppendMenuW(m, 0x800, 0, None)  # separador
        u.AppendMenuW(m, 0, 3, "Sair")
        pt = wintypes.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        u.SetForegroundWindow(hwnd)
        cmd = u.TrackPopupMenu(m, 0x0100 | 0x0002 | 0x0020, pt.x, pt.y, 0, hwnd, None)  # RETURNCMD|RIGHTBUTTON|BOTTOMALIGN
        u.PostMessageW(hwnd, 0, 0, 0)
        u.DestroyMenu(m)
        if cmd in (1, 2, 3):
            self.on_cmd({1: "open", 2: "toggle", 3: "quit"}[cmd])

    def _proc(self, hwnd, msg, wparam, lparam):
        u = self.api[0]
        try:
            if msg == self.WM_CB:
                ev = lparam & 0xFFFF
                if ev in (0x0202, 0x0203):      # clique / duplo clique esquerdo
                    self.on_cmd("open")
                elif ev in (0x0205, 0x007B):    # botão direito / menu de contexto
                    self._menu(hwnd)
                return 0
            if self.taskbar_msg and msg == self.taskbar_msg:  # explorer reiniciou: recoloca o ícone
                self._notify(0)
                return 0
            if msg == 0x0010:                   # WM_CLOSE
                u.DestroyWindow(hwnd)
                return 0
            if msg == 0x0002:                   # WM_DESTROY
                self._notify(2)
                u.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return u.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _run(self):
        try:
            self.api = u, sh, gd, k = self._api()
            self._wndproc = self.WNDPROC(self._proc)
            hinst = k.GetModuleHandleW(None)
            wc = self.WNDCLASSW()
            wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = self._wndproc, hinst, "PoE2AutoPotionTray"
            u.RegisterClassW(ctypes.byref(wc))
            self.hwnd = u.CreateWindowExW(0, "PoE2AutoPotionTray", "PoE2AP", 0, 0, 0, 0, 0, None, None, hinst, None)
            self.taskbar_msg = u.RegisterWindowMessageW("TaskbarCreated")
            self.hicon = self._icon(self.is_armed())
            self.ok = bool(self.hwnd) and bool(self._notify(0))  # NIM_ADD
            self.ready.set()
            if not self.ok:
                return
            msg = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            self.ok = False
        finally:
            self.ready.set()

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.ready.wait(3)
        return self.ok

    def set_armed(self, armed):
        if not self.ok:
            return
        try:
            old = self.hicon
            self.hicon = self._icon(armed)
            self.tip = f"Auto Potion PoE2 - {'LIGADO' if armed else 'desligado'}"
            self._notify(1)  # NIM_MODIFY
            if old:
                self.api[0].DestroyIcon(old)
        except Exception:
            pass

    def stop(self):
        try:
            if self.ok and self.hwnd:
                self.api[0].PostMessageW(self.hwnd, 0x0010, 0, 0)
                if self.thread:
                    self.thread.join(1.0)
            if self.hicon:
                self.api[0].DestroyIcon(self.hicon)
        except Exception:
            pass
        self.ok = False


