# -*- coding: utf-8 -*-
"""Mirror Assistant - select a window/region, mirror it live, and swap A/D and Left/Right.

Windows 10 2004+ / Windows 11, Python 3.10+ (standard library only, no third-party packages).

Usage:
  * Starts hidden in the notification area; no auto-start, exits when closed.
  * Press F8 (or double-click the tray icon) to open the full-screen selector:
    drag to select a region, or click a window to use its client area.
  * A topmost mirror window that is excluded from screen capture covers the region
    and shows the horizontally flipped image (no capture recursion).
  * While mirroring, A/D are swapped when the game window is in the foreground.
  * F9 show/hide the mirror; F10 toggle A/D; Ctrl+Alt+Q quits at any time.
  * The mouse works directly in the mirrored view; events are mapped back to the game.
  * Right-click the tray icon for the full menu; launching again just opens F8.
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import sys
import threading
import time
import traceback
from ctypes import wintypes

APP_NAME = "Mirror Assistant"
APP_VERSION = "1.2"
TARGET_FPS = 30  # render rate; raise to 45/60 for smoother motion (more CPU)
_TAG = APP_VERSION.replace(".", "_")
WINDOW_CLASS = "MirrorAssistantMirrorWindow"
MUTEX_NAME = f"Local\\MirrorAssistant_SingleInstance_{_TAG}"

# ---------------------------------------------------------------- Theme
BG = "#12141a"
BG_INNER = "#171a21"
BORDER = "#2b313d"
FG = "#e8ebf1"
MUTED = "#8d96a8"
ACCENT = "#4c8dff"
GREEN = "#37d39b"
BTN_BG = "#1e2330"
BTN_HOVER = "#2a3244"
BTN_ON = "#233b63"
BTN_ON_HOVER = "#2d4a7a"
FONT = "Segoe UI"

# ---------------------------------------------------------------- Constants
SRCCOPY = 0x00CC0020
COLORONCOLOR = 3
WDA_EXCLUDEFROMCAPTURE = 0x11
LWA_ALPHA = 0x2

WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_POPUP = 0x80000000

GWL_EXSTYLE = -20
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = -1
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

GA_ROOT = 2
MONITOR_DEFAULTTONEAREST = 2
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_NCHITTEST = 0x0084
WM_MOUSEACTIVATE = 0x0021
WM_CAPTURECHANGED = 0x0215
HTTRANSPARENT = -1
HTCLIENT = 1
MA_NOACTIVATE = 3
CS_DBLCLKS = 0x0008

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL = 0x020A
WM_MOUSEHWHEEL = 0x020E

WH_KEYBOARD_LL = 13
HC_ACTION = 0
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WM_QUIT = 0x0012
LLKHF_INJECTED = 0x10

VK_A, VK_D = 0x41, 0x44
VK_LEFT, VK_RIGHT = 0x25, 0x27
VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x11, 0x12, 0x5B, 0x5C
VK_F8, VK_F9, VK_F10 = 0x77, 0x78, 0x79
HOTKEYS = {VK_F8: "select", VK_F9: "show", VK_F10: "ad"}
# Keys that swap left/right after mirroring: A/D and the arrow keys
SWAP_KEYS = {VK_A: VK_D, VK_D: VK_A, VK_LEFT: VK_RIGHT, VK_RIGHT: VK_LEFT}

MAGIC_EXTRA = 0x4D495252  # "MIRR"

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

ERROR_ALREADY_EXISTS = 183

# Tray / menu
TRAY_CLASS = f"MirrorAssistantTrayWnd_{_TAG}"
TRAY_MSG = 0x8001          # WM_APP + 1
TRAY_SELECT = 0x8002       # wake an existing instance and open the selector
MENU_SELECT, MENU_SHOW, MENU_AD, MENU_PANEL, MENU_LAST, MENU_QUIT = range(1, 7)
MENU_MOUSE = 7
MENU_ELEVATE = 8
VK_Q = 0x51

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO = 0x1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x10
MF_STRING, MF_GRAYED, MF_CHECKED, MF_SEPARATOR = 0x0, 0x1, 0x8, 0x800
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x2, 0x80, 0x100
WM_NULL = 0x0000
SM_CXSMICON = 49

try:
    import tkinter as tk
    import tkinter.font as tkfont
except Exception as _exc:  # pragma: no cover
    tk = None
    tkfont = None
    _TK_ERROR = _exc
else:
    _TK_ERROR = None


# ---------------------------------------------------------------- Win32
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
winmm = ctypes.WinDLL("winmm")

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
LONG_PTR = ctypes.c_ssize_t
HHOOK = wintypes.HANDLE
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wintypes.HDC), ("fErase", wintypes.BOOL), ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL), ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", SID_AND_ATTRIBUTES)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HANDLE), ("szTip", ctypes.c_wchar * 128),
        ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
        ("szInfo", ctypes.c_wchar * 256), ("uVersion", wintypes.UINT),
        ("szInfoTitle", ctypes.c_wchar * 64), ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID), ("hBalloonIcon", wintypes.HANDLE),
    ]


def _proto(fn, res, *args):
    fn.restype = res
    fn.argtypes = list(args)
    return fn


_proto(user32.SetProcessDpiAwarenessContext, wintypes.BOOL, ctypes.c_void_p)
_proto(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_proto(user32.MonitorFromPoint, wintypes.HMONITOR, wintypes.POINT, wintypes.DWORD)
_proto(user32.GetMonitorInfoW, wintypes.BOOL, wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
_proto(user32.GetDC, wintypes.HDC, wintypes.HWND)
_proto(user32.ReleaseDC, ctypes.c_int, wintypes.HWND, wintypes.HDC)
_proto(user32.RegisterClassExW, wintypes.ATOM, ctypes.c_void_p)
_proto(user32.CreateWindowExW, wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
       wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
       wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p)
_proto(user32.DestroyWindow, wintypes.BOOL, wintypes.HWND)
_proto(user32.ShowWindow, wintypes.BOOL, wintypes.HWND, ctypes.c_int)
_proto(user32.SetWindowPos, wintypes.BOOL, wintypes.HWND, wintypes.HWND, ctypes.c_int,
       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT)
_proto(user32.SetLayeredWindowAttributes, wintypes.BOOL, wintypes.HWND, wintypes.DWORD,
       ctypes.c_ubyte, wintypes.DWORD)
_proto(user32.SetWindowDisplayAffinity, wintypes.BOOL, wintypes.HWND, wintypes.DWORD)
_proto(user32.GetWindowLongPtrW, LONG_PTR, wintypes.HWND, ctypes.c_int)
_proto(user32.SetWindowLongPtrW, LONG_PTR, wintypes.HWND, ctypes.c_int, LONG_PTR)
_proto(user32.BeginPaint, wintypes.HDC, wintypes.HWND, ctypes.POINTER(PAINTSTRUCT))
_proto(user32.EndPaint, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(PAINTSTRUCT))
_proto(user32.InvalidateRect, wintypes.BOOL, wintypes.HWND, ctypes.c_void_p, wintypes.BOOL)
_proto(user32.UpdateWindow, wintypes.BOOL, wintypes.HWND)
_proto(user32.DefWindowProcW, LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_proto(user32.LoadCursorW, wintypes.HANDLE, wintypes.HINSTANCE, ctypes.c_void_p)
_proto(user32.EnumWindows, wintypes.BOOL, WNDENUMPROC, wintypes.LPARAM)
_proto(user32.IsWindowVisible, wintypes.BOOL, wintypes.HWND)
_proto(user32.IsIconic, wintypes.BOOL, wintypes.HWND)
_proto(user32.GetWindowTextW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_proto(user32.GetClassNameW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_proto(user32.GetWindowRect, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_proto(user32.GetClientRect, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_proto(user32.ClientToScreen, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.POINT))
_proto(user32.GetAncestor, wintypes.HWND, wintypes.HWND, wintypes.UINT)
_proto(user32.GetForegroundWindow, wintypes.HWND)
_proto(user32.GetWindowThreadProcessId, wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_proto(user32.SetForegroundWindow, wintypes.BOOL, wintypes.HWND)
_proto(user32.GetAsyncKeyState, ctypes.c_short, ctypes.c_int)
_proto(user32.SetWindowsHookExW, HHOOK, ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
_proto(user32.UnhookWindowsHookEx, wintypes.BOOL, HHOOK)
_proto(user32.CallNextHookEx, LRESULT, HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
_proto(user32.GetMessageW, ctypes.c_int, ctypes.POINTER(wintypes.MSG), wintypes.HWND,
       wintypes.UINT, wintypes.UINT)
_proto(user32.TranslateMessage, wintypes.BOOL, ctypes.POINTER(wintypes.MSG))
_proto(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wintypes.MSG))
_proto(user32.PostThreadMessageW, wintypes.BOOL, wintypes.DWORD, wintypes.UINT,
       wintypes.WPARAM, wintypes.LPARAM)
_proto(user32.SendInput, wintypes.UINT, wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_proto(user32.MapVirtualKeyW, wintypes.UINT, wintypes.UINT, wintypes.UINT)
_proto(user32.keybd_event, None, ctypes.c_ubyte, ctypes.c_ubyte, wintypes.DWORD, ULONG_PTR)
_proto(user32.MessageBoxW, ctypes.c_int, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
       wintypes.UINT)
_proto(user32.GetCursorPos, wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
_proto(user32.ScreenToClient, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.POINT))
_proto(user32.ChildWindowFromPointEx, wintypes.HWND, wintypes.HWND, wintypes.POINT, wintypes.UINT)
_proto(user32.IsWindow, wintypes.BOOL, wintypes.HWND)
_proto(user32.SetCapture, wintypes.HWND, wintypes.HWND)
_proto(user32.ReleaseCapture, wintypes.BOOL)
_proto(user32.FindWindowW, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
_proto(user32.PostMessageW, wintypes.BOOL, wintypes.HWND, wintypes.UINT,
       wintypes.WPARAM, wintypes.LPARAM)
_proto(user32.LoadImageW, wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPCWSTR,
       wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT)
_proto(user32.LoadIconW, wintypes.HANDLE, wintypes.HINSTANCE, ctypes.c_void_p)
_proto(user32.DestroyIcon, wintypes.BOOL, wintypes.HANDLE)
_proto(shell32.Shell_NotifyIconW, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p)
_proto(user32.CreatePopupMenu, wintypes.HMENU)
_proto(user32.AppendMenuW, wintypes.BOOL, wintypes.HMENU, wintypes.UINT,
       ctypes.c_size_t, wintypes.LPCWSTR)
_proto(user32.DestroyMenu, wintypes.BOOL, wintypes.HMENU)
_proto(user32.SetMenuDefaultItem, wintypes.BOOL, wintypes.HMENU, wintypes.UINT, wintypes.UINT)
_proto(user32.TrackPopupMenu, wintypes.UINT, wintypes.HMENU, wintypes.UINT,
       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p)
_proto(user32.SetForegroundWindow, wintypes.BOOL, wintypes.HWND)

_proto(gdi32.CreateCompatibleDC, wintypes.HDC, wintypes.HDC)
_proto(gdi32.CreateCompatibleBitmap, wintypes.HBITMAP, wintypes.HDC, ctypes.c_int, ctypes.c_int)
_proto(gdi32.SelectObject, wintypes.HGDIOBJ, wintypes.HDC, wintypes.HGDIOBJ)
_proto(gdi32.DeleteDC, wintypes.BOOL, wintypes.HDC)
_proto(gdi32.DeleteObject, wintypes.BOOL, wintypes.HGDIOBJ)
_proto(gdi32.BitBlt, wintypes.BOOL, wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
       ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD)
_proto(gdi32.StretchBlt, wintypes.BOOL, wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
       ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
       wintypes.DWORD)
_proto(gdi32.SetStretchBltMode, ctypes.c_int, wintypes.HDC, ctypes.c_int)
_proto(gdi32.CreateSolidBrush, wintypes.HBRUSH, wintypes.DWORD)
_proto(user32.FillRect, ctypes.c_int, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH)

_proto(kernel32.GetModuleHandleW, wintypes.HINSTANCE, wintypes.LPCWSTR)
_proto(kernel32.GetCurrentThreadId, wintypes.DWORD)
_proto(kernel32.CreateMutexW, wintypes.HANDLE, ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
_proto(kernel32.OpenProcess, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_proto(kernel32.CloseHandle, wintypes.BOOL, wintypes.HANDLE)
_proto(advapi32.OpenProcessToken, wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
       ctypes.POINTER(wintypes.HANDLE))
_proto(advapi32.GetTokenInformation, wintypes.BOOL, wintypes.HANDLE, ctypes.c_int,
       ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
_proto(advapi32.GetSidSubAuthorityCount, ctypes.c_void_p, ctypes.c_void_p)
_proto(advapi32.GetSidSubAuthority, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD)
_proto(shell32.ShellExecuteW, ctypes.c_ssize_t, wintypes.HWND, wintypes.LPCWSTR,
       wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int)

_proto(winmm.timeBeginPeriod, wintypes.UINT, wintypes.UINT)
_proto(winmm.timeEndPeriod, wintypes.UINT, wintypes.UINT)

_proto(dwmapi.DwmGetWindowAttribute, ctypes.c_long, wintypes.HWND, wintypes.DWORD,
       ctypes.c_void_p, wintypes.DWORD)

# ---------------------------------------------------------------- Logging / config


def _state_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "MirrorAssistant")


try:
    _dir = _state_dir()
    os.makedirs(_dir, exist_ok=True)
    LOG_PATH: str | None = os.path.join(_dir, "mirror_assistant.log")
    STATE_PATH: str | None = os.path.join(_dir, "state.json")
except Exception:
    try:
        _dir = os.path.dirname(os.path.abspath(__file__))
        LOG_PATH = os.path.join(_dir, "mirror_assistant.log")
        STATE_PATH = os.path.join(_dir, "state.json")
    except Exception:
        LOG_PATH = None
        STATE_PATH = None


def log(message: str) -> None:
    try:
        if not LOG_PATH:
            return
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 256 * 1024:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n")
    except Exception:
        pass


def enable_dpi_awareness() -> None:
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def virtual_screen() -> tuple[int, int, int, int]:
    return (user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))


def work_area(x: int, y: int) -> tuple[int, int, int, int]:
    monitor = user32.MonitorFromPoint(wintypes.POINT(x, y), MONITOR_DEFAULTTONEAREST)
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        r = info.rcWork
        return (r.left, r.top, r.right - r.left, r.bottom - r.top)
    return virtual_screen()


def window_title(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value.strip()


def window_class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def frame_rect(hwnd) -> tuple[int, int, int, int] | None:
    rect = wintypes.RECT()
    try:
        if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS,
                                        ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
            w, h = rect.right - rect.left, rect.bottom - rect.top
            if w > 0 and h > 0:
                return (rect.left, rect.top, w, h)
    except Exception:
        pass
    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        w, h = rect.right - rect.left, rect.bottom - rect.top
        if w > 0 and h > 0:
            return (rect.left, rect.top, w, h)
    return None


def client_rect(hwnd) -> tuple[int, int, int, int] | None:
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0:
        return None
    point = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(point))
    return (point.x, point.y, w, h)


def is_cloaked(hwnd) -> bool:
    value = wintypes.DWORD()
    try:
        if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(value),
                                        ctypes.sizeof(value)) == 0:
            return bool(value.value)
    except Exception:
        pass
    return False


INTEGRITY_MEDIUM = 0x2000
INTEGRITY_HIGH = 0x3000


def process_integrity(pid: int) -> int:
    """Return the process integrity level (0x1000 low / 0x2000 medium / 0x3000 high / 0x4000 system), or -1."""
    handle = None
    token = None
    try:
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not handle:
            return -1
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(handle, 0x0008, ctypes.byref(token)):
            return -1
        size = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, 25, None, 0, ctypes.byref(size))
        if not size.value:
            return -1
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, 25, buffer, size,
                                            ctypes.byref(size)):
            return -1
        label = ctypes.cast(buffer, ctypes.POINTER(TOKEN_MANDATORY_LABEL)).contents
        sid = label.Label.Sid
        count_ptr = advapi32.GetSidSubAuthorityCount(sid)
        if not count_ptr:
            return -1
        count = ctypes.cast(count_ptr, ctypes.POINTER(ctypes.c_ubyte)).contents.value
        if count <= 0:
            return -1
        rid_ptr = advapi32.GetSidSubAuthority(sid, count - 1)
        if not rid_ptr:
            return -1
        return int(ctypes.cast(rid_ptr, ctypes.POINTER(wintypes.DWORD)).contents.value)
    except Exception:
        return -1
    finally:
        if token:
            kernel32.CloseHandle(token)
        if handle:
            kernel32.CloseHandle(handle)


def current_integrity() -> int:
    return process_integrity(os.getpid())


def relaunch_as_admin() -> bool:
    try:
        script = os.path.abspath(__file__)
        result = shell32.ShellExecuteW(None, "runas", sys.executable,
                                       f'"{script}" --restart', os.path.dirname(script), 1)
        log(f"Requesting administrator restart: {result}")
        return result > 32
    except Exception:
        log("Administrator restart failed\n" + traceback.format_exc())
        return False


def is_alt_down() -> bool:
    return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN))


def rect_intersect(a, b) -> tuple[int, int, int, int] | None:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2 = min(a[0] + a[2], b[0] + b[2])
    y2 = min(a[1] + a[3], b[1] + b[3])
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2 - x1, y2 - y1)


def point_in(rect, x: int, y: int) -> bool:
    return rect[0] <= x < rect[0] + rect[2] and rect[1] <= y < rect[1] + rect[3]


class WindowInfo:
    __slots__ = ("hwnd", "root", "title", "cls", "frame", "client", "pid")

    def __init__(self, hwnd, root, title, cls, frame, client, pid):
        self.hwnd = hwnd
        self.root = root
        self.title = title
        self.cls = cls
        self.frame = frame
        self.client = client
        self.pid = pid

    @property
    def label(self) -> str:
        return self.title or self.cls

    def best_rect(self):
        if self.client and self.client[2] >= 120 and self.client[3] >= 90:
            return self.client
        return self.frame


SKIP_CLASSES = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow",
    "Windows.Internal.Shell.TabProxyWindow", "MultitaskingViewFrame",
    "ForegroundStaging", "TaskListThumbnailWnd", "EdgeUiInputTopWndClass",
}


def enum_windows() -> list[WindowInfo]:
    result: list[WindowInfo] = []
    own_pid = os.getpid()
    vrect = virtual_screen()

    def callback(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            if window_pid(hwnd) == own_pid:
                return True
            cls = window_class(hwnd)
            if cls in SKIP_CLASSES:
                return True
            if is_cloaked(hwnd):
                return True
            frame = frame_rect(hwnd)
            if frame is None or frame[2] < 24 or frame[3] < 24:
                return True
            if not rect_intersect(frame, vrect):
                return True
            title = window_title(hwnd)
            if not title and cls == "ApplicationFrameWindow":
                return True
            result.append(WindowInfo(hwnd, user32.GetAncestor(hwnd, GA_ROOT), title, cls,
                                     frame, client_rect(hwnd), window_pid(hwnd)))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(callback), 0)
    except Exception:
        log("EnumWindows failed\n" + traceback.format_exc())
    return result


def pick_window(windows: list[WindowInfo], x: int, y: int) -> WindowInfo | None:
    for info in windows:
        if point_in(info.frame, x, y):
            return info
    return None


def set_excluded(hwnd) -> bool:
    try:
        return bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
    except Exception:
        return False


def set_click_through(hwnd, enabled: bool) -> None:
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    new_style = (style | WS_EX_TRANSPARENT) if enabled else (style & ~WS_EX_TRANSPARENT)
    if new_style != style:
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new_style)
        user32.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER |
                            SWP_NOACTIVATE | SWP_FRAMECHANGED)


def make_no_activate(hwnd) -> None:
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)


# ---------------------------------------------------------------- Mirror window


MOUSE_MESSAGES = (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK,
                  WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP,
                  WM_MOUSEWHEEL, WM_MOUSEHWHEEL)


class MirrorWindow:
    """Topmost mirror window: draw directly from the screen DC with a reversed StretchBlt,

    and forward mouse events to the game in the original coordinate space.
    Hover, clicks, drag and wheel are handled by the game, so the cursor never jumps.
    """

    def __init__(self) -> None:
        self.hwnd = None
        self.region = None
        self.visible = False
        self.excluded = False
        self.capture_mouse = True
        self.on_mouse = None
        self._draw_lock = threading.Lock()
        self._captured = False
        self._wndproc = WNDPROC(self._on_message)
        self._create_window()

    def _create_window(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = CS_DBLCLKS
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, 32512)
        wc.lpszClassName = WINDOW_CLASS
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            if err != 1410:
                log(f"RegisterClassEx failed: {err}")
        ex_style = (WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED |
                    WS_EX_NOACTIVATE)
        self.hwnd = user32.CreateWindowExW(ex_style, WINDOW_CLASS, "", WS_POPUP,
                                           0, 0, 100, 100, None, None, hinst, None)
        if not self.hwnd:
            log(f"CreateWindowEx failed: {ctypes.get_last_error()}")
            return
        user32.SetLayeredWindowAttributes(self.hwnd, 0, 255, LWA_ALPHA)
        log(f"Mirror window created hwnd={self.hwnd}")

    # -- show / hide
    def show(self, region) -> None:
        if not self.hwnd:
            return
        x, y, w, h = region
        if w < 8 or h < 8:
            return
        self.region = region
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, x, y, w, h,
                            SWP_NOACTIVATE | SWP_SHOWWINDOW)
        self.set_capture_mouse(self.capture_mouse)
        self.visible = True
        self.excluded = set_excluded(self.hwnd)
        if not self.excluded:
            log("Warning: system does not support capture exclusion (WDA_EXCLUDEFROMCAPTURE)")

    def hide(self) -> None:
        self.visible = False
        if self.hwnd:
            user32.ShowWindow(self.hwnd, SW_HIDE)

    def raise_top(self) -> None:
        if self.hwnd and self.visible:
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def set_capture_mouse(self, enabled: bool) -> None:
        """True: the mirror receives mouse events and forwards them; False: click-through."""
        self.capture_mouse = enabled
        if self.hwnd:
            set_click_through(self.hwnd, not enabled)

    # -- render: screen -> window in one mirrored StretchBlt, no intermediate bitmap
    def render(self) -> bool:
        if not (self.hwnd and self.visible and self.region):
            return False
        hdc = user32.GetDC(self.hwnd)
        if not hdc:
            return False
        try:
            return self._blit(hdc)
        finally:
            user32.ReleaseDC(self.hwnd, hdc)

    def _blit(self, hdc) -> bool:
        region = self.region
        if not (region and self.hwnd) or not hdc:
            return False
        x, y, w, h = region
        client = wintypes.RECT()
        if not user32.GetClientRect(self.hwnd, ctypes.byref(client)):
            return False
        dw, dh = client.right, client.bottom
        if dw <= 0 or dh <= 0 or w <= 0 or h <= 0:
            return False
        with self._draw_lock:
            screen = user32.GetDC(None)
            if not screen:
                return False
            try:
                gdi32.SetStretchBltMode(hdc, COLORONCOLOR)
                return bool(gdi32.StretchBlt(hdc, 0, 0, dw, dh, screen,
                                             x + w, y, -w, h, SRCCOPY))
            finally:
                user32.ReleaseDC(None, screen)

    def on_screen_rect(self):
        if not self.hwnd:
            return None
        rect = wintypes.RECT()
        if user32.GetWindowRect(self.hwnd, ctypes.byref(rect)):
            return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
        return None

    def destroy(self) -> None:
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None

    # -- window messages
    def _on_message(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                if not self._blit(hdc):
                    brush = gdi32.CreateSolidBrush(0)
                    r = wintypes.RECT(0, 0, 1, 1)
                    user32.FillRect(hdc, ctypes.byref(r), brush)
                    gdi32.DeleteObject(brush)
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_NCHITTEST:
                return HTTRANSPARENT if not self.capture_mouse else HTCLIENT
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg == WM_CAPTURECHANGED:
                self._captured = False
                return 0
            if self.capture_mouse and self.on_mouse and self.region and msg in MOUSE_MESSAGES:
                self._handle_mouse(hwnd, msg, wparam, lparam)
                return 0
        except Exception:
            log("Mirror window message error\n" + traceback.format_exc())
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _handle_mouse(self, hwnd, msg, wparam, lparam) -> None:
        x = ctypes.c_short(lparam & 0xFFFF).value
        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
        if msg in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
            sx, sy = x, y
        else:
            sx = self.region[0] + x
            sy = self.region[1] + y
        try:
            self.on_mouse(msg, sx, sy, wparam)
        except Exception:
            log("Mouse event forwarding failed\n" + traceback.format_exc())
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN):
            if not self._captured:
                user32.SetCapture(hwnd)
                self._captured = True
        elif msg in (WM_LBUTTONUP, WM_RBUTTONUP, WM_MBUTTONUP):
            if self._captured:
                user32.ReleaseCapture()
                self._captured = False


class MirrorRenderer(threading.Thread):
    """Dedicated render thread: steady 30fps, never blocks the Tk thread."""

    def __init__(self, mirror: MirrorWindow) -> None:
        super().__init__(daemon=True, name="MirrorRenderer")
        self.mirror = mirror
        self._stop_event = threading.Event()
        self._active = threading.Event()
        self._period = False

    def run(self) -> None:
        interval = 1.0 / TARGET_FPS
        frames = 0
        total_ms = 0.0
        started = 0.0
        while not self._stop_event.is_set():
            if not self._active.is_set():
                if self._period:
                    try:
                        winmm.timeEndPeriod(1)
                    except Exception:
                        pass
                    self._period = False
                self._stop_event.wait(0.2)
                continue
            if not self._period:
                try:
                    winmm.timeBeginPeriod(1)
                except Exception:
                    pass
                self._period = True
            t0 = time.perf_counter()
            try:
                self.mirror.render()
            except Exception:
                log("Mirror render error\n" + traceback.format_exc())
            cost = time.perf_counter() - t0
            frames += 1
            total_ms += cost * 1000.0
            if frames == 1:
                started = t0
            if frames >= 120:
                wall = max(0.001, t0 - started)
                log(f"Mirror render {frames / wall:.1f} fps, avg {total_ms / frames:.1f} ms/frame")
                frames = 0
                total_ms = 0.0
            delay = interval - cost
            if delay > 0.001:
                self._stop_event.wait(delay)
            else:
                time.sleep(0.001)
        if self._period:
            try:
                winmm.timeEndPeriod(1)
            except Exception:
                pass

    def set_active(self, active: bool) -> None:
        if active:
            self._active.set()
        else:
            self._active.clear()

    def stop(self) -> None:
        self._stop_event.set()
        self._active.set()
        if self.is_alive():
            self.join(1.5)


# ---------------------------------------------------------------- Keyboard hook


class KeyRemapper(threading.Thread):
    """WH_KEYBOARD_LL global hook: swap A/D and Left/Right, plus global hotkeys."""

    def __init__(self, gate, on_hotkey) -> None:
        super().__init__(daemon=True, name="KeyRemapper")
        self.gate = gate
        self.on_hotkey = on_hotkey
        self.hook = None
        self.thread_id = None
        self.error = None
        self._held_hotkeys: set[int] = set()
        self._proc = HOOKPROC(self._hook_proc)
        self._stopping = False

    def run(self) -> None:
        self.thread_id = kernel32.GetCurrentThreadId()
        self.hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc,
                                             kernel32.GetModuleHandleW(None), 0)
        if not self.hook:
            self.error = ctypes.get_last_error()
            log(f"SetWindowsHookEx failed: {self.error}")
            return
        log("Keyboard hook installed")
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnhookWindowsHookEx(self.hook)
        self.hook = None
        log("Keyboard hook removed")

    def stop(self, timeout: float = 2.0) -> None:
        self._stopping = True
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        if self.is_alive():
            self.join(timeout)

    def _hook_proc(self, n_code, wparam, lparam):
        if n_code == HC_ACTION:
            try:
                kb = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not (kb.flags & LLKHF_INJECTED):
                    vk = int(kb.vkCode)
                    is_down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    is_up = wparam in (WM_KEYUP, WM_SYSKEYUP)
                    if is_down or is_up:
                        if vk in (VK_F8, VK_F9, VK_F10):
                            if is_down:
                                if vk not in self._held_hotkeys:
                                    self._held_hotkeys.add(vk)
                                    try:
                                        self.on_hotkey(HOTKEYS[vk])
                                    except Exception:
                                        log("Hotkey callback error\n" + traceback.format_exc())
                            else:
                                self._held_hotkeys.discard(vk)
                            return 1
                        if (vk == VK_Q and is_down
                                and user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
                                and user32.GetAsyncKeyState(VK_MENU) & 0x8000):
                            try:
                                self.on_hotkey("quit")
                            except Exception:
                                log("Quit hotkey error\n" + traceback.format_exc())
                            return 1
                        if vk in SWAP_KEYS and not is_alt_down():
                            if self.gate() and self._send_key(SWAP_KEYS[vk], is_down):
                                return 1
            except Exception:
                log("Keyboard hook error\n" + traceback.format_exc())
        return user32.CallNextHookEx(self.hook, n_code, wparam, lparam)

    def release_keys(self) -> None:
        for vk in (VK_A, VK_D, VK_LEFT, VK_RIGHT):
            try:
                self._send_key(vk, False)
            except Exception:
                pass

    @staticmethod
    def _send_key(vk: int, down: bool) -> bool:
        scan = user32.MapVirtualKeyW(vk, 0) & 0xFF
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.ki.wVk = 0
        inp.ki.wScan = scan or vk
        inp.ki.dwFlags = KEYEVENTF_SCANCODE | (0 if down else KEYEVENTF_KEYUP)
        inp.ki.time = 0
        inp.ki.dwExtraInfo = MAGIC_EXTRA
        try:
            if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) == 1:
                return True
        except Exception:
            log("SendInput error\n" + traceback.format_exc())
        try:
            user32.keybd_event(vk, scan, 0 if down else KEYEVENTF_KEYUP, MAGIC_EXTRA)
            return True
        except Exception:
            log("keybd_event error\n" + traceback.format_exc())
        return False


# ---------------------------------------------------------------- Tray icon


class TrayIcon:
    """Notification-area icon: context menu, balloon tips, double-click to select."""

    def __init__(self, app: "App") -> None:
        self.app = app
        self.hwnd = None
        self.icon = None
        self._owned_icon = False
        self.added = False
        self.actions: queue.Queue = queue.Queue()
        self._wndproc = WNDPROC(self._on_message)
        self._create_window()
        self._load_icon()
        self._add()

    def _create_window(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = TRAY_CLASS
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom and ctypes.get_last_error() != 1410:
            log(f"Tray class registration failed: {ctypes.get_last_error()}")
        self.hwnd = user32.CreateWindowExW(WS_EX_TOOLWINDOW, TRAY_CLASS, "", WS_POPUP,
                                           0, 0, 0, 0, None, None, hinst, None)
        log(f"Tray window hwnd={self.hwnd}")

    def _load_icon(self) -> None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mirror.ico")
        size = user32.GetSystemMetrics(SM_CXSMICON) or 16
        hicon = None
        try:
            if os.path.exists(path):
                hicon = user32.LoadImageW(None, path, IMAGE_ICON, size, size, LR_LOADFROMFILE)
        except Exception:
            hicon = None
        self._owned_icon = bool(hicon)
        self.icon = hicon or user32.LoadIconW(None, 32512)

    def _nid(self) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        return nid

    def _add(self) -> None:
        if not self.hwnd:
            return
        nid = self._nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = TRAY_MSG
        nid.hIcon = self.icon
        nid.szTip = "Mirror Assistant - F8 to select - Ctrl+Alt+Q to quit"
        ok = shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self.added = bool(ok)
        log(f"Tray icon: {'added' if ok else 'failed'}")

    def remove(self) -> None:
        if not self.hwnd:
            return
        try:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))
        except Exception:
            pass
        self.added = False
        if self.icon and self._owned_icon:
            try:
                user32.DestroyIcon(self.icon)
            except Exception:
                pass
        self.icon = None

    def set_tooltip(self, text: str) -> None:
        if not self.added:
            return
        nid = self._nid()
        nid.uFlags = NIF_TIP
        nid.szTip = text[:127]
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def balloon(self, title: str, text: str) -> None:
        if not self.added:
            return
        nid = self._nid()
        nid.uFlags = NIF_INFO
        nid.szInfoTitle = title[:63]
        nid.szInfo = text[:255]
        nid.dwInfoFlags = NIIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def show_menu(self) -> None:
        try:
            menu = user32.CreatePopupMenu()
            if not menu:
                return
            user32.AppendMenuW(menu, MF_STRING, MENU_SELECT, "Select Mirror Area    F8")
            if self.app.region:
                label = "Hide Mirror    F9" if self.app.mirror.visible else "Show Mirror    F9"
                user32.AppendMenuW(menu, MF_STRING, MENU_SHOW, label)
                user32.AppendMenuW(menu, MF_STRING, MENU_LAST, "Use Last Area")
            else:
                user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, MENU_SHOW, "Show Mirror    F9")
                user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, MENU_LAST, "Use Last Area")
            user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if self.app.ad_on else 0),
                               MENU_AD, "Swap A/D + Arrows    F10")
            user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if self.app.mouse_mirror_on else 0),
                               MENU_MOUSE, "Mouse Mirror (in-view input)")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, MENU_PANEL,
                               "Hide Control Panel" if self.app.panel.visible else "Show Control Panel")
            if not self.app.elevated:
                user32.AppendMenuW(menu, MF_STRING, MENU_ELEVATE, "Restart as Administrator")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, MENU_QUIT, "Quit    Ctrl+Alt+Q")
            user32.SetMenuDefaultItem(menu, MENU_SELECT, 0)
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self.hwnd)
            cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                                        pt.x, pt.y, 0, self.hwnd, None)
            user32.DestroyMenu(menu)
            user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
            if cmd:
                # only enqueue from the native window proc; never call Tk here
                self.actions.put(int(cmd))
        except Exception:
            log("Tray menu error\n" + traceback.format_exc())

    def _on_message(self, hwnd, msg, wparam, lparam):
        try:
            if msg == TRAY_MSG:
                event = int(lparam) & 0xFFFF
                if event == WM_RBUTTONUP:
                    self.show_menu()
                elif event == WM_LBUTTONDBLCLK:
                    self.actions.put("select")
                return 0
            if msg == TRAY_SELECT:
                self.actions.put("select")
                return 0
        except Exception:
            log("Tray message error\n" + traceback.format_exc())
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


# ---------------------------------------------------------------- Region selector


class RegionSelector:
    """Full-screen translucent selector: drag a region, or click a window client area."""

    HINT_WIDTH, HINT_HEIGHT = 780, 54

    def __init__(self, app: "App", on_done, on_cancel) -> None:
        self.app = app
        self.on_done = on_done
        self.on_cancel = on_cancel
        self.windows = enum_windows()
        self.vx, self.vy, self.vw, self.vh = virtual_screen()
        self.start = None
        self.dragging = False
        self.hover_info = None
        self.finished = False
        self.top = None
        self.hint = None

        self._build_overlay()
        self._build_hint()
        log(f"Selector opened: screen {self.vx},{self.vy} {self.vw}x{self.vh}, {len(self.windows)} windows")

    # -- build
    def _build_overlay(self) -> None:
        self.top = tk.Toplevel(self.app.root)
        self.top.withdraw()
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.attributes("-alpha", 0.34)
        self.top.configure(bg="#000000", cursor="crosshair")
        self.canvas = tk.Canvas(self.top, width=self.vw, height=self.vh, bg="#000000",
                                highlightthickness=0, bd=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.top.geometry(f"{self.vw}x{self.vh}+0+0")
        self.top.update_idletasks()
        hwnd = int(self.top.frame(), 16)
        user32.SetWindowPos(hwnd, HWND_TOPMOST, self.vx, self.vy, self.vw, self.vh,
                            SWP_NOACTIVATE | SWP_SHOWWINDOW)
        self.top.deiconify()
        self.top.lift()
        try:
            self.top.focus_force()
        except Exception:
            pass
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.top.bind("<Escape>", lambda _e: self._cancel())
        self.top.bind("<ButtonPress-3>", lambda _e: self._cancel())
        self.top.protocol("WM_DELETE_WINDOW", self._cancel)

    def _build_hint(self) -> None:
        self.hint = tk.Toplevel(self.app.root)
        self.hint.withdraw()
        self.hint.overrideredirect(True)
        self.hint.attributes("-topmost", True)
        self.hint.attributes("-alpha", 0.95)
        self.hint.configure(bg="#0d0f14")
        self._hint_font = tkfont.Font(family=FONT, size=10)
        self.hint_canvas = tk.Canvas(self.hint, width=self.HINT_WIDTH, height=self.HINT_HEIGHT,
                                     bg="#0d0f14", highlightthickness=1,
                                     highlightbackground="#3b4452")
        self.hint_canvas.pack()
        self.hint_text = self.hint_canvas.create_text(
            self.HINT_WIDTH // 2, self.HINT_HEIGHT // 2, text="",
            fill="#e8ebf1", font=(FONT, 10))
        self.hint.geometry(f"{self.HINT_WIDTH}x{self.HINT_HEIGHT}+0+0")
        self.hint.update_idletasks()
        self.hint_hwnd = int(self.hint.frame(), 16)
        make_no_activate(self.hint_hwnd)
        set_click_through(self.hint_hwnd, True)
        self.hint_y = self.vy + 28
        self.hint.deiconify()
        self.hint.lift()
        self._hint("Drag to select the game area    ·    Click a window to use its content    ·    Esc / right-click to cancel")

    def _hint(self, text: str) -> None:
        if not self.hint:
            return
        try:
            self.hint_canvas.itemconfigure(self.hint_text, text=text)
            width = max(520, self._hint_font.measure(text) + 56)
            self.hint_canvas.configure(width=width - 2)
            self.hint_canvas.coords(self.hint_text, (width - 2) // 2, self.HINT_HEIGHT // 2)
            hx = self.vx + (self.vw - width) // 2
            user32.SetWindowPos(self.hint_hwnd, HWND_TOPMOST, hx, self.hint_y, width,
                                self.HINT_HEIGHT, SWP_NOACTIVATE)
        except Exception:
            pass

    # -- events
    def _on_motion(self, event) -> None:
        if self.dragging or not self.start is None:
            return
        info = pick_window(self.windows, event.x + self.vx, event.y + self.vy)
        if info is not self.hover_info:
            self.hover_info = info
            self._draw_hover(info)
            if info is None:
                self._hint("Drag to select the game area    ·    Click a window to use its content    ·    Esc / right-click to cancel")
            else:
                title = info.label if len(info.label) <= 42 else info.label[:42] + "…"
                self._hint(f"Click to select: {title}    ·    or drag to select any area")

    def _on_press(self, event) -> None:
        self.start = (event.x, event.y)
        self.dragging = False
        self.canvas.delete("sel")
        self.canvas.delete("hover")
        self._draw_hover(None)
        self._hint("Hold and drag to select    ·    Esc / right-click to cancel")

    def _on_drag(self, event) -> None:
        if not self.start:
            return
        x0, y0 = self.start
        x1 = max(0, min(self.vw, event.x))
        y1 = max(0, min(self.vh, event.y))
        if abs(x1 - x0) > 5 or abs(y1 - y0) > 5:
            self.dragging = True
        if not self.dragging:
            return
        self.canvas.delete("sel")
        self.canvas.create_rectangle(x0, y0, x1, y1, outline="#ffffff", width=2, tags="sel")
        w, h = abs(x1 - x0), abs(y1 - y0)
        self._hint(f"Selected {w} × {h}    ·    Release to confirm    ·    Esc to cancel")

    def _on_release(self, event) -> None:
        if self.finished or not self.start:
            return
        x0, y0 = self.start
        x1, y1 = event.x, event.y
        self.start = None
        if not self.dragging or abs(x1 - x0) < 6 or abs(y1 - y0) < 6:
            sx, sy = event.x + self.vx, event.y + self.vy
            info = pick_window(self.windows, sx, sy)
            if info is None:
                self._cancel()
                return
            rect = info.best_rect()
            self.app.on_region_selected(rect, info)
            self._close()
            return
        w, h = abs(x1 - x0), abs(y1 - y0)
        if w < 24 or h < 24:
            self._cancel()
            return
        sx = self.vx + min(x0, x1)
        sy = self.vy + min(y0, y1)
        info = pick_window(self.windows, sx + w // 2, sy + h // 2)
        self.app.on_region_selected((sx, sy, w, h), info)
        self._close()

    def _draw_hover(self, info: WindowInfo | None) -> None:
        self.canvas.delete("hover")
        self.canvas.delete("hoverlabel")
        if info is None:
            return
        rect = info.best_rect()
        x, y = rect[0] - self.vx, rect[1] - self.vy
        w, h = rect[2], rect[3]
        self.canvas.create_rectangle(x, y, x + w, y + h, outline="#4c8dff", width=2,
                                     dash=(6, 4), tags="hover")

    def _cancel(self) -> None:
        if self.finished:
            return
        self._close()
        self.on_cancel()

    def _close(self) -> None:
        if self.finished:
            return
        self.finished = True
        for window in (self.hint, self.top):
            try:
                if window is not None:
                    window.destroy()
            except Exception:
                pass
        log("Selector closed")


# ---------------------------------------------------------------- Control panel


class FlatButton(tk.Frame):
    """Custom flat button with on/off colors."""

    def __init__(self, master, text, command, kind="normal", width=None):
        super().__init__(master, bg=BTN_BG, cursor="hand2", padx=10, pady=5)
        self.command = command
        self.kind = kind
        self.active = False
        self.enabled = True
        self.label = tk.Label(self, text=text, bg=BTN_BG, fg=FG, font=(FONT, 9))
        self.label.pack()
        if width:
            self.configure(width=width)
            self.pack_propagate(False)
        for widget in (self, self.label):
            widget.bind("<Button-1>", self._click)
            widget.bind("<Enter>", self._enter)
            widget.bind("<Leave>", self._leave)

    def set_text(self, text: str) -> None:
        if self.label.cget("text") != text:
            self.label.configure(text=text)

    def set_active(self, active: bool) -> None:
        if self.active != active:
            self.active = active
            self._refresh()

    def set_enabled(self, enabled: bool) -> None:
        if self.enabled != enabled:
            self.enabled = enabled
            self._refresh()

    def _bg(self) -> str:
        if not self.enabled:
            return BG_INNER
        if self.active:
            return BTN_ON
        return BTN_BG

    def _refresh(self) -> None:
        bg = self._bg()
        self.configure(bg=bg)
        self.label.configure(bg=bg, fg=(MUTED if not self.enabled else FG))

    def _enter(self, _event) -> None:
        if not self.enabled:
            return
        bg = BTN_ON_HOVER if self.active else BTN_HOVER
        self.configure(bg=bg)
        self.label.configure(bg=bg)

    def _leave(self, _event) -> None:
        self._refresh()

    def _click(self, _event) -> None:
        if self.enabled and self.command:
            self.command()


class ControlPanel:
    def __init__(self, app: "App") -> None:
        self.app = app
        root = tk.Tk()
        self.root = root
        root.withdraw()
        root.overrideredirect(True)
        root.configure(bg=BG)
        root.attributes("-topmost", True)

        self.width, self.height = 620, 96
        root.geometry(f"{self.width}x{self.height}+0+0")

        border = tk.Frame(root, bg=BORDER)
        border.pack(fill="both", expand=True)
        body = tk.Frame(border, bg=BG)
        body.pack(fill="both", expand=True, padx=1, pady=1)

        header = tk.Frame(body, bg=BG, cursor="fleur")
        header.pack(fill="x", padx=14, pady=(9, 0))
        close = tk.Label(header, text="✕", bg=BG, fg=MUTED, font=(FONT, 10), cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", lambda _e: self.app.close_panel())
        close.bind("<Enter>", lambda _e: close.configure(fg="#ffffff"))
        close.bind("<Leave>", lambda _e: close.configure(fg=MUTED))
        self.dot = tk.Canvas(header, width=10, height=10, bg=BG, highlightthickness=0)
        self.dot.pack(side="left", pady=(3, 0))
        self.dot_id = self.dot.create_oval(1, 1, 9, 9, fill="#5a6272", outline="")
        tk.Label(header, text=APP_NAME, bg=BG, fg=FG, font=(FONT, 10, "bold")).pack(
            side="left", padx=(8, 0))
        self.status = tk.Label(header, text="No area selected", bg=BG, fg=MUTED, font=(FONT, 9),
                               anchor="w")
        self.status.pack(side="left", padx=(12, 8), fill="x", expand=True)

        for widget in (header, self.status):
            widget.bind("<ButtonPress-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)

        self.buttons = tk.Frame(body, bg=BG)
        self.buttons.pack(fill="x", padx=12, pady=(9, 0))
        self.btn_select = FlatButton(self.buttons, "Select Area  F8", self.app.start_selection)
        self.btn_select.pack(side="left", padx=(0, 6))
        self.btn_show = FlatButton(self.buttons, "Hide  F9", self.app.toggle_show)
        self.btn_show.pack(side="left", padx=(0, 6))
        self.btn_ad = FlatButton(self.buttons, "Swap A/D + Arrows: On  F10", self.app.toggle_ad,
                                 kind="primary")
        self.btn_ad.pack(side="left", padx=(0, 6))
        self.btn_mouse = FlatButton(self.buttons, "Mouse Mirror: On", self.app.toggle_mouse_mirror,
                                    kind="primary")
        self.btn_mouse.pack(side="left", padx=(0, 6))
        self.btn_quit = FlatButton(self.buttons, "Quit", self.app.quit)
        self.btn_quit.pack(side="right")

        root.update_idletasks()
        self.width = max(560, root.winfo_reqwidth())
        self.height = root.winfo_reqheight()
        root.geometry(f"{self.width}x{self.height}+0+0")
        root.update_idletasks()
        self.hwnd = int(root.frame(), 16)
        log(f"Panel hwnd={self.hwnd} size {self.width}x{self.height}")
        make_no_activate(self.hwnd)
        vx, vy, vw, vh = work_area(0, 0)
        self.x = max(vx, vx + (vw - self.width) // 2)
        self.y = max(vy, vy + vh - self.height - 10)
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, self.x, self.y, self.width, self.height,
                            SWP_NOACTIVATE)
        set_excluded(self.hwnd)
        self._drag_offset = (0, 0)
        self._visible = False

    def apply_state(self, visible: bool, has_region: bool, ad_on: bool,
                    mouse_mirror: bool) -> None:
        self.dot.itemconfigure(self.dot_id, fill=(GREEN if visible else "#5a6272"))
        self.btn_show.set_text("Hide  F9" if visible else "Show  F9")
        self.btn_show.set_enabled(has_region)
        self.btn_ad.set_text(f"Swap A/D + Arrows: {'On' if ad_on else 'Off'}  F10")
        self.btn_ad.set_active(ad_on)
        self.btn_mouse.set_text(f"Mouse Mirror: {'On' if mouse_mirror else 'Off'}")
        self.btn_mouse.set_active(mouse_mirror)

    def set_status(self, text: str) -> None:
        if self.status.cget("text") != text:
            self.status.configure(text=text)

    @property
    def visible(self) -> bool:
        return self._visible

    def show(self) -> None:
        previous = user32.GetForegroundWindow()
        self.root.geometry(f"{self.width}x{self.height}+{self.x}+{self.y}")
        self.root.deiconify()
        self.root.update_idletasks()
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, self.x, self.y, self.width, self.height,
                            SWP_NOACTIVATE | SWP_SHOWWINDOW)
        set_excluded(self.hwnd)
        self.raise_top()
        self._visible = True
        if previous and previous != self.hwnd:
            try:
                user32.SetForegroundWindow(previous)
            except Exception:
                pass

    def hide(self) -> None:
        self.root.withdraw()
        self._visible = False

    def toggle(self) -> None:
        if self._visible:
            self.hide()
        else:
            self.show()

    def raise_top(self) -> None:
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def _drag_start(self, event) -> None:
        self._drag_offset = (event.x_root - self.x, event.y_root - self.y)

    def _drag_move(self, event) -> None:
        self.x = event.x_root - self._drag_offset[0]
        self.y = event.y_root - self._drag_offset[1]
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, self.x, self.y, 0, 0,
                            SWP_NOSIZE | SWP_NOACTIVATE)

    def destroy(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass


# ---------------------------------------------------------------- Main app


def find_legacy_instances() -> list:
    found = []

    def callback(hwnd, _lparam):
        try:
            cls = window_class(hwnd)
            if cls.startswith("MirrorAssistantTrayWnd") and cls != TRAY_CLASS:
                found.append((int(hwnd), cls))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(callback), 0)
    except Exception:
        pass
    return found


class App:
    def __init__(self) -> None:
        self.panel = None
        self.root = None
        self.tray = None
        self.mirror = MirrorWindow()
        self.mirror.on_mouse = self._on_mirror_mouse
        self.renderer = MirrorRenderer(self.mirror)
        self.region: tuple[int, int, int, int] | None = None
        self.source: WindowInfo | None = None
        self.ad_on = True
        self.mouse_mirror_on = True
        self.elevated = current_integrity() >= INTEGRITY_HIGH
        self._elevate_asked = False
        self._hotkeys: queue.Queue = queue.Queue()
        self._selector: RegionSelector | None = None
        self._gate_state = (False, None, 0)
        self.hook = KeyRemapper(self._swap_gate, self._queue_hotkey)

        self._load_state()
        self.panel = ControlPanel(self)
        self.root = self.panel.root
        self.root.report_callback_exception = self._on_tk_error
        self._status_hold_until = 0.0
        self._mirror_was_visible = False
        self._gate_was_active = False
        try:
            self.tray = TrayIcon(self)
        except Exception:
            log("Tray creation failed\n" + traceback.format_exc())
            self.tray = None
        self.renderer.start()
        self._apply_state()
        self._start_hook()
        self._poll_hotkeys()
        self._update_tick()
        self.root.after(1500, self._raise_watchdog)
        self.root.after(900, self._startup_hint)
        if not (self.tray and self.tray.added):
            # no tray icon: show the panel so the user still has controls
            self.root.after(300, self.show_panel)
            self.root.after(700, lambda: self._hold_status(
                "Tray icon unavailable; showing the control panel. Closing it will exit.", 10))
        if "--restart" in sys.argv:
            # elevated restart: go straight to selection to pick the game again
            self.root.after(900, self.start_selection)

    # -- state
    def _on_tk_error(self, exc_type, exc_value, exc_tb):
        log("Tk callback error\n" + "".join(traceback.format_exception(exc_type, exc_value, exc_tb)))

    def _hold_status(self, text: str, seconds: float = 6.0) -> None:
        self.panel.set_status(text)
        self._status_hold_until = time.time() + seconds

    def _apply_state(self) -> None:
        visible = self.mirror.visible
        self.panel.apply_state(visible, self.region is not None, self.ad_on,
                               self.mouse_mirror_on)
        self._gate_state = (self.ad_on, self.region, self.source.root if self.source else 0)
        if visible and self.region:
            x, y, w, h = self.region
            source = f" · {self.source.label[:26]}" if self.source else ""
            self.panel.set_status(f"Mirroring {w}×{h}{source}")
        elif self.region:
            x, y, w, h = self.region
            self.panel.set_status(f"Area {w}×{h} · mirror hidden")
        else:
            self.panel.set_status("No area selected · drag to select or click a window")
        if self.tray:
            ad_text = "A/D on" if self.ad_on else "A/D off"
            mouse_text = "mouse mirror on" if self.mouse_mirror_on else "mouse mirror off"
            if not self.elevated:
                ad_text += " (standard user)"
            if visible and self.region:
                self.tray.set_tooltip(
                    f"Mirror Assistant v{APP_VERSION} · mirroring {self.region[2]}×{self.region[3]} · "
                    f"{ad_text} · {mouse_text}")
            elif self.region:
                self.tray.set_tooltip(
                    f"Mirror Assistant · last area {self.region[2]}×{self.region[3]} · F8 to reselect")
            else:
                self.tray.set_tooltip(f"Mirror Assistant v{APP_VERSION} · F8 to select · Ctrl+Alt+Q to quit")

    def _swap_gate(self) -> bool:
        ad_on, region, source_root = self._gate_state
        if not ad_on or not region or not self.mirror.visible:
            return False
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        if window_pid(hwnd) == os.getpid():
            return False
        if source_root and user32.GetAncestor(hwnd, GA_ROOT) == source_root:
            return True
        # a foreground window covering part of the mirror counts as using the mirror
        rect = frame_rect(hwnd)
        if not rect:
            return False
        inter = rect_intersect(rect, region)
        if not inter:
            return False
        return inter[2] * inter[3] >= 0.2 * region[2] * region[3]

    # -- mouse: map mirror events back to the original coordinates
    def _target_at(self, sx: int, sy: int):
        """Find the deepest child window under a screen point (browsers render into a child)."""
        target = self.source.hwnd if self.source else 0
        if not target or not user32.IsWindow(target):
            return 0, None
        current = target
        for _ in range(8):
            point = wintypes.POINT(int(sx), int(sy))
            if not user32.ScreenToClient(current, ctypes.byref(point)):
                return 0, None
            child = user32.ChildWindowFromPointEx(current, point, 0x0007)
            if not child or child == current:
                return current, point
            current = child
        point = wintypes.POINT(int(sx), int(sy))
        user32.ScreenToClient(current, ctypes.byref(point))
        return current, point

    def _on_mirror_mouse(self, msg: int, sx: int, sy: int, wparam: int) -> None:
        region = self.region
        if not (region and self.source):
            return
        x0, _y0, w, _h = region
        mx = x0 + (w - 1 - (sx - x0))
        my = sy
        target, point = self._target_at(mx, my)
        if not target:
            return
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN) and self.source.root:
            # clicking the mirror returns focus to the game (best effort)
            try:
                if user32.GetForegroundWindow() != self.source.root:
                    user32.SetForegroundWindow(self.source.root)
            except Exception:
                pass
        if msg in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
            lparam = ((my & 0xFFFF) << 16) | (mx & 0xFFFF)
        else:
            lparam = ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF)
        user32.PostMessageW(target, msg, wparam, lparam)

    # -- hotkeys
    def _queue_hotkey(self, action: str) -> None:
        self._hotkeys.put(action)

    def _poll_hotkeys(self) -> None:
        try:
            while True:
                action = self._hotkeys.get_nowait()
                if action == "select":
                    self.start_selection()
                elif action == "show":
                    self.toggle_show()
                elif action == "ad":
                    self.toggle_ad()
                elif action == "quit":
                    self.quit()
        except queue.Empty:
            pass
        except Exception:
            log("Hotkey handling error\n" + traceback.format_exc())
        if self.tray:
            try:
                while True:
                    action = self.tray.actions.get_nowait()
                    if isinstance(action, str):
                        if action == "select":
                            self.start_selection()
                    else:
                        self.on_tray_menu(action)
            except queue.Empty:
                pass
            except Exception:
                log("Tray action error\n" + traceback.format_exc())
        self.root.after(50, self._poll_hotkeys)

    def _start_hook(self) -> None:
        self.hook.start()
        self.root.after(600, self._check_hook)

    def _check_hook(self) -> None:
        if self.hook.error:
            self._hold_status(f"Keyboard hook failed (error {self.hook.error}); A/D swap unavailable", 10)
            log(f"Keyboard hook error {self.hook.error}")

    # -- mirror display
    def _show_mirror(self) -> None:
        if not self.region:
            return
        self.mirror.set_capture_mouse(self.mouse_mirror_on and self.source is not None)
        self.mirror.show(self.region)
        self.renderer.set_active(True)

    def _hide_mirror(self) -> None:
        self.renderer.set_active(False)
        self.mirror.hide()

    # -- selection
    def start_selection(self) -> None:
        if self._selector is not None:
            return
        try:
            self._mirror_was_visible = self.mirror.visible
            self._hide_mirror()
            self._apply_state()
            self._selector = RegionSelector(self, self.on_region_selected, self._on_select_cancel)
        except Exception:
            log("Failed to open the selector\n" + traceback.format_exc())
            self.panel.set_status("Failed to open the selector; see the log")
            self._selector = None

    def _on_select_cancel(self) -> None:
        self._selector = None
        if self.region and self._mirror_was_visible:
            self._show_mirror()
        self._apply_state()
        if self.panel.visible:
            self.panel.raise_top()

    def on_region_selected(self, region, info: WindowInfo | None) -> None:
        self._selector = None
        x, y, w, h = region
        if w < 24 or h < 24:
            return
        self.region = (int(x), int(y), int(w), int(h))
        self.source = info
        self.ad_on = True  # enable A/D on a fresh selection, avoid a stale off state
        self._save_state()
        self._start_mirror()
        if self.tray and self.tray.added:
            self.tray.balloon("Mirror enabled",
                              "A/D and Left/Right are swapped; the mouse works directly in the mirrored view")
        if info and not self.elevated and process_integrity(info.pid) > current_integrity():
            # the target runs elevated: a standard-user process cannot receive/send its input
            self.root.after(300, self._ask_elevate)
        if info and info.root:
            try:
                user32.SetForegroundWindow(info.root)
            except Exception:
                pass

    def _start_mirror(self) -> None:
        if not self.region:
            return
        self._show_mirror()
        self._apply_state()
        if self.panel.visible:
            self.panel.raise_top()
        if not self.mirror.excluded:
            on_screen = self.mirror.on_screen_rect()
            if on_screen and rect_intersect(on_screen, self.region):
                self._hide_mirror()
                self._apply_state()
                self._hold_status("Capture exclusion unsupported; mirror hidden. Try a smaller game window.", 10)

    # -- panel / tray
    def _startup_hint(self) -> None:
        try:
            legacy = find_legacy_instances()
            if legacy:
                log(f"Legacy instance detected: {legacy}")
                user32.MessageBoxW(
                    None,
                    "An older Mirror Assistant instance is still running (multiple tray icons may exist).\n\n"
                    "Right-click the old tray icon and choose Quit, then use this version;"
                    " otherwise its global hotkeys may intercept F8 / F10.\n\n"
                    f"This version is v{APP_VERSION}; its tray tooltip includes the version.",
                    f"Mirror Assistant v{APP_VERSION}", 0x00000040 | 0x00040000)
            if self.tray and self.tray.added:
                tip = f"v{APP_VERSION} started: press F8 to select an area, Ctrl+Alt+Q to quit"
                if not self.elevated:
                    tip += ". If the game runs as administrator, use the admin launcher."
                self.tray.balloon("Mirror Assistant", tip)
        except Exception:
            pass

    def show_panel(self) -> None:
        if not self.panel:
            return
        self.panel.show()
        self._apply_state()

    def hide_panel(self) -> None:
        if self.panel:
            self.panel.hide()

    def toggle_panel(self) -> None:
        if not self.panel:
            return
        self.panel.toggle()
        if self.panel.visible:
            self._apply_state()

    def close_panel(self) -> None:
        # with a tray icon, X hides the panel; without it, X exits
        if self.tray and self.tray.added:
            self.hide_panel()
        else:
            self.quit()

    def use_last_region(self) -> None:
        if self.region:
            self._start_mirror()
            log(f"Using last area {self.region}")

    def _ask_elevate(self) -> None:
        if self.elevated or self._elevate_asked:
            return
        self._elevate_asked = True
        text = ("The game window is running with administrator privileges.\n\n"
                "Windows blocks a standard-user Mirror Assistant from receiving or sending its keyboard/mouse input, "
                "so A/D swapping, arrow-key swapping and mouse interaction will not work.\n\n"
                "Restart Mirror Assistant as administrator now?\n"
                "(You will need to press F8 and select the area again.)")
        try:
            result = user32.MessageBoxW(None, text, "Mirror Assistant - Administrator required",
                                        0x00000004 | 0x00000030 |
                                        0x00040000 | 0x00010000)
        except Exception:
            result = 7
        if result == 6:  # IDYES
            if relaunch_as_admin():
                self.root.after(200, self.quit)
            else:
                self._hold_status("Elevation failed: right-click the program and choose Run as administrator", 12)
                log("Elevation failed; continuing as a standard user")

    def on_tray_menu(self, cmd: int) -> None:
        if cmd == MENU_SELECT:
            self.start_selection()
        elif cmd == MENU_SHOW:
            self.toggle_show()
        elif cmd == MENU_AD:
            self.toggle_ad()
        elif cmd == MENU_MOUSE:
            self.toggle_mouse_mirror()
        elif cmd == MENU_ELEVATE:
            if relaunch_as_admin():
                self.root.after(200, self.quit)
        elif cmd == MENU_PANEL:
            self.toggle_panel()
        elif cmd == MENU_LAST:
            self.use_last_region()
        elif cmd == MENU_QUIT:
            self.quit()

    # -- actions
    def toggle_show(self) -> None:
        if not self.region:
            return
        if self.mirror.visible:
            self._hide_mirror()
        else:
            self._show_mirror()
            if self.panel.visible:
                self.panel.raise_top()
        self._apply_state()
        log(f"Mirror visible: {self.mirror.visible}")

    def toggle_ad(self) -> None:
        self.ad_on = not self.ad_on
        if not self.ad_on:
            try:
                self.hook.release_keys()
            except Exception:
                pass
        self._save_state()
        self._apply_state()
        log(f"A/D swap: {self.ad_on}")

    def toggle_mouse_mirror(self) -> None:
        self.mouse_mirror_on = not self.mouse_mirror_on
        self.mirror.set_capture_mouse(self.mouse_mirror_on and self.source is not None)
        self._save_state()
        self._apply_state()
        log(f"Mouse mirror: {self.mouse_mirror_on}")

    # -- timers
    def _update_tick(self) -> None:
        try:
            active = self._swap_gate()
            if active != self._gate_was_active:
                fg = user32.GetForegroundWindow()
                log(f"A/D active={active} · foreground={window_class(fg) if fg else '-'} "
                    f"'{window_title(fg)[:40] if fg else ''}'")
            if self._gate_was_active and not active:
                self.hook.release_keys()
            self._gate_was_active = active
            if self.panel:
                self.panel.apply_state(self.mirror.visible, self.region is not None,
                                       self.ad_on, self.mouse_mirror_on)
                if (self.region and self.mirror.visible and self.mirror.excluded
                        and time.time() >= self._status_hold_until):
                    x, y, w, h = self.region
                    label = self.source.label[:26] if self.source else "no window bound"
                    self.panel.set_status(f"Mirroring {w}×{h} · {label}")
        except Exception:
            log("Panel refresh error\n" + traceback.format_exc())
        self.root.after(400, self._update_tick)

    def _raise_watchdog(self) -> None:
        try:
            if self.mirror.visible:
                self.mirror.raise_top()
                if self.panel.visible:
                    self.panel.raise_top()
        except Exception:
            pass
        self.root.after(4000, self._raise_watchdog)

    # -- config
    def _load_state(self) -> None:
        if not STATE_PATH or not os.path.exists(STATE_PATH):
            return
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            region = data.get("region")
            if isinstance(region, list) and len(region) == 4:
                candidate = tuple(int(v) for v in region)
                if candidate[2] >= 64 and candidate[3] >= 64 and rect_intersect(
                        candidate, virtual_screen()):
                    self.region = candidate
            self.ad_on = bool(data.get("ad_on", True))
            self.mouse_mirror_on = bool(data.get("mouse_mirror_on", True))
        except Exception:
            log("Failed to load state\n" + traceback.format_exc())

    def _save_state(self) -> None:
        if not STATE_PATH:
            return
        try:
            os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
            with open(STATE_PATH, "w", encoding="utf-8") as handle:
                json.dump({"region": list(self.region) if self.region else None,
                           "ad_on": self.ad_on,
                           "mouse_mirror_on": self.mouse_mirror_on},
                          handle, ensure_ascii=False)
        except Exception:
            log("Failed to save state\n" + traceback.format_exc())

    # -- quit
    def quit(self) -> None:
        log("Quit")
        try:
            if self.tray:
                self.tray.remove()
        except Exception:
            pass
        try:
            self.hook.release_keys()
        except Exception:
            pass
        try:
            self.hook.stop()
        except Exception:
            pass
        try:
            self.renderer.stop()
        except Exception:
            pass
        try:
            self.mirror.destroy()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()


# ---------------------------------------------------------------- Entry point


def main() -> None:
    enable_dpi_awareness()
    if "--restart" in sys.argv:
        # elevated restart: wait for the old instance to release the mutex and tray window
        time.sleep(2.0)
    existing = user32.FindWindowW(TRAY_CLASS, None)
    if existing:
        # already running: wake its selector, then exit
        user32.PostMessageW(existing, TRAY_SELECT, 0, 0)
        return
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        user32.MessageBoxW(None, f"{APP_NAME} is already running.", APP_NAME, 0x40)
        return
    log(f"=== {APP_NAME} {APP_VERSION} started ===")
    app = None
    try:
        app = App()
        app.run()
    finally:
        if app is not None:
            try:
                app.hook.stop()
            except Exception:
                pass
        log("=== Finished ===")


if __name__ == "__main__":
    if tk is None:
        user32.MessageBoxW(None, f"Startup failed: tkinter not found.\n{_TK_ERROR}", APP_NAME, 0x10)
        sys.exit(1)
    try:
        main()
    except Exception:
        detail = traceback.format_exc()
        log("Startup failed\n" + detail)
        try:
            user32.MessageBoxW(None, f"{APP_NAME} failed to start:\n\n{detail[-1200:]}", APP_NAME, 0x10)
        except Exception:
            pass
        sys.exit(1)
