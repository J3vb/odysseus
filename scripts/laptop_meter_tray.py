"""Odysseus Companion: the tray icon next to the Windows clock for laptop_meter.py.

Uses the Windows API through ctypes, so nothing has to be installed. The icon
shows three live bars (CPU, GPU, RAM); hovering gives the numbers, a click opens
Odysseus and the right mouse button gives a menu.
"""

import ctypes
import os
import struct
from ctypes import wintypes

APP_NAME = "Odysseus Companion"
ICON_SIZE = 32
FULL_PERCENT = 90
BAR_COLOR = (0x5C, 0xC8, 0xE8)
WARNING_COLOR = (0xF0, 0xAD, 0x4E)
TRACK_COLOR = (0x80, 0x80, 0x80)

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_ENDSESSION = 0x0016
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_TRAY = 0x8001
WM_REFRESH = 0x8002
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
MF_STRING, MF_GRAYED, MF_SEPARATOR = 0x0, 0x1, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x2, 0x100
MENU_OPEN, MENU_STOP = 1, 2
ERROR_ALREADY_EXISTS = 183


def tooltip(stats):
    ram, gpu = stats["ram"], stats["gpu"]
    parts = [f"CPU {stats['cpu']['percent']}%"]
    if gpu:
        parts.append(f"GPU {gpu['percent']}%")
    parts.append(f"RAM {ram['percent']}%")
    if gpu:
        parts.append(f"GPU memory {gpu['memory_percent']}%")
    return "\n".join([APP_NAME, *parts])


def bars(stats):
    """Return (percent, almost full) for CPU, GPU and RAM."""
    ram, gpu = stats["ram"], stats["gpu"]
    return [
        (stats["cpu"]["percent"], False),
        (gpu["percent"], gpu["memory_percent"] >= FULL_PERCENT) if gpu else (0, False),
        (ram["percent"], ram["percent"] >= FULL_PERCENT),
    ]


def icon_image(values):
    """Draw three upright bars as the 32-bit image format Windows icons use."""
    rows = []
    for y in range(ICON_SIZE):
        row = bytearray()
        for x in range(ICON_SIZE):
            column, offset = divmod(x, 11)
            if offset >= 9 or not 1 <= y < ICON_SIZE - 1:
                row += bytes(4)
                continue
            percent, full = values[column]
            height = max(2, round((ICON_SIZE - 2) * percent / 100))
            if y >= ICON_SIZE - 1 - height:
                red, green, blue = WARNING_COLOR if full else BAR_COLOR
                row += bytes((blue, green, red, 255))
            else:
                red, green, blue = TRACK_COLOR
                row += bytes((blue, green, red, 90))
        rows.append(bytes(row))
    header = struct.pack(
        "<IiiHHIIiiII", 40, ICON_SIZE, ICON_SIZE * 2, 1, 32, 0, 0, 0, 0, 0, 0
    )
    mask = bytes(ICON_SIZE * ICON_SIZE // 8)
    return header + b"".join(reversed(rows)) + mask


def claim_single_instance():
    """Return a handle to keep open, or None when the companion already runs."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel32.CreateMutexW(None, False, "Local\\OdysseusCompanion")
    return None if ctypes.get_last_error() == ERROR_ALREADY_EXISTS else handle


def release_single_instance(handle):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle(handle)


class Tray:
    """Hidden window that owns the icon. Create and run it on one thread."""

    def __init__(self, url, note=lambda: ""):
        self._url = url
        self._note = note
        self._stats = None
        self._icon = None
        self._added = False
        self._load_api()
        self._create_window()

    def _load_api(self):
        lresult = ctypes.c_ssize_t
        self._user32 = user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._shell32 = shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self._kernel32 = kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._window_proc_type = ctypes.WINFUNCTYPE(
            lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        class WindowClass(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("window_proc", self._window_proc_type),
                ("class_extra", ctypes.c_int),
                ("window_extra", ctypes.c_int),
                ("instance", wintypes.HINSTANCE),
                ("icon", wintypes.HICON),
                ("cursor", wintypes.HANDLE),
                ("background", wintypes.HBRUSH),
                ("menu_name", wintypes.LPCWSTR),
                ("class_name", wintypes.LPCWSTR),
            ]

        class NotifyIconData(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD),
                ("window", wintypes.HWND),
                ("id", wintypes.UINT),
                ("flags", wintypes.UINT),
                ("callback_message", wintypes.UINT),
                ("icon", wintypes.HICON),
                ("tip", wintypes.WCHAR * 128),
                ("state", wintypes.DWORD),
                ("state_mask", wintypes.DWORD),
                ("info", wintypes.WCHAR * 256),
                ("version", wintypes.UINT),
                ("info_title", wintypes.WCHAR * 64),
                ("info_flags", wintypes.DWORD),
                ("guid", ctypes.c_byte * 16),
                ("balloon_icon", wintypes.HICON),
            ]

        self._window_class_type = WindowClass
        self._notify_type = NotifyIconData
        signatures = {
            (kernel32, "GetModuleHandleW"): (wintypes.HMODULE, [wintypes.LPCWSTR]),
            (user32, "RegisterClassW"): (wintypes.ATOM, [ctypes.POINTER(WindowClass)]),
            (user32, "CreateWindowExW"): (
                wintypes.HWND,
                [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
                + [ctypes.c_int] * 4
                + [wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID],
            ),
            (user32, "DefWindowProcW"): (
                lresult,
                [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
            ),
            (user32, "PostMessageW"): (
                wintypes.BOOL,
                [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
            ),
            (user32, "RegisterWindowMessageW"): (wintypes.UINT, [wintypes.LPCWSTR]),
            (user32, "GetMessageW"): (
                ctypes.c_int,
                [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT],
            ),
            (user32, "TranslateMessage"): (wintypes.BOOL, [ctypes.POINTER(wintypes.MSG)]),
            (user32, "DispatchMessageW"): (lresult, [ctypes.POINTER(wintypes.MSG)]),
            (user32, "PostQuitMessage"): (None, [ctypes.c_int]),
            (user32, "DestroyWindow"): (wintypes.BOOL, [wintypes.HWND]),
            (user32, "CreateIconFromResourceEx"): (
                wintypes.HICON,
                [ctypes.c_char_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                + [ctypes.c_int, ctypes.c_int, wintypes.UINT],
            ),
            (user32, "DestroyIcon"): (wintypes.BOOL, [wintypes.HICON]),
            (user32, "CreatePopupMenu"): (wintypes.HMENU, []),
            (user32, "AppendMenuW"): (
                wintypes.BOOL,
                [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR],
            ),
            (user32, "DestroyMenu"): (wintypes.BOOL, [wintypes.HMENU]),
            (user32, "GetCursorPos"): (wintypes.BOOL, [ctypes.POINTER(wintypes.POINT)]),
            (user32, "SetForegroundWindow"): (wintypes.BOOL, [wintypes.HWND]),
            (user32, "TrackPopupMenu"): (
                ctypes.c_int,
                [wintypes.HMENU, wintypes.UINT]
                + [ctypes.c_int] * 3
                + [wintypes.HWND, wintypes.LPVOID],
            ),
            (shell32, "Shell_NotifyIconW"): (
                wintypes.BOOL,
                [wintypes.DWORD, ctypes.POINTER(NotifyIconData)],
            ),
        }
        for (library, name), (result, arguments) in signatures.items():
            function = getattr(library, name)
            function.restype = result
            function.argtypes = arguments

    def _create_window(self):
        instance = self._kernel32.GetModuleHandleW(None)
        self._window_proc = self._window_proc_type(self._on_message)
        window_class = self._window_class_type()
        window_class.window_proc = self._window_proc
        window_class.instance = instance
        window_class.class_name = "OdysseusCompanion"
        if not self._user32.RegisterClassW(ctypes.byref(window_class)):
            raise ctypes.WinError(ctypes.get_last_error())
        # Explorer sends this when the taskbar appears, also after a restart of it.
        self._taskbar_created = self._user32.RegisterWindowMessageW("TaskbarCreated")
        self._window = self._user32.CreateWindowExW(
            0, "OdysseusCompanion", APP_NAME, 0,
            0, 0, 0, 0, None, None, instance, None,
        )
        if not self._window:
            raise ctypes.WinError(ctypes.get_last_error())

    def update(self, stats):
        """Show new numbers. May be called from another thread."""
        self._stats = stats
        self._user32.PostMessageW(self._window, WM_REFRESH, 0, 0)

    def close(self):
        """Remove the icon and end run(). May be called from another thread."""
        self._user32.PostMessageW(self._window, WM_CLOSE, 0, 0)

    def run(self):
        """Handle clicks until the user picks Stop in the menu or close() is called."""
        message = wintypes.MSG()
        while self._user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            self._user32.TranslateMessage(ctypes.byref(message))
            self._user32.DispatchMessageW(ctypes.byref(message))

    def _notify(self, action):
        data = self._notify_type()
        data.size = ctypes.sizeof(data)
        data.window = self._window
        data.id = 1
        if action != NIM_DELETE:
            data.flags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            data.callback_message = WM_TRAY
            data.icon = self._icon
            data.tip = tooltip(self._stats)
        return bool(self._shell32.Shell_NotifyIconW(action, ctypes.byref(data)))

    def _refresh(self):
        if self._stats is None:
            return
        image = icon_image(bars(self._stats))
        icon = self._user32.CreateIconFromResourceEx(
            image, len(image), True, 0x00030000, ICON_SIZE, ICON_SIZE, 0
        )
        if not icon:
            return
        previous, self._icon = self._icon, icon
        if not (self._added and self._notify(NIM_MODIFY)):
            self._added = self._notify(NIM_ADD)
        if previous:
            self._user32.DestroyIcon(previous)

    def _show_menu(self):
        menu = self._user32.CreatePopupMenu()
        if self._stats:
            for line in tooltip(self._stats).splitlines()[1:]:
                self._user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, line)
            if note := self._note():
                self._user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, note)
            self._user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        self._user32.AppendMenuW(menu, MF_STRING, MENU_OPEN, "Open Odysseus")
        self._user32.AppendMenuW(menu, MF_STRING, MENU_STOP, f"Stop {APP_NAME}")
        point = wintypes.POINT()
        self._user32.GetCursorPos(ctypes.byref(point))
        # Without these two calls the menu stays open after a click elsewhere.
        self._user32.SetForegroundWindow(self._window)
        choice = self._user32.TrackPopupMenu(
            menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, point.x, point.y, 0, self._window, None
        )
        self._user32.PostMessageW(self._window, WM_NULL, 0, 0)
        self._user32.DestroyMenu(menu)
        if choice == MENU_OPEN:
            os.startfile(self._url)
        elif choice == MENU_STOP:
            self._user32.DestroyWindow(self._window)

    def _on_message(self, window, message, wparam, lparam):
        if message == WM_REFRESH:
            self._refresh()
        elif message == self._taskbar_created:
            self._added = False
            self._refresh()
        elif message == WM_TRAY and lparam == WM_LBUTTONUP:
            os.startfile(self._url)
        elif message == WM_TRAY and lparam == WM_RBUTTONUP:
            self._show_menu()
        elif message == WM_CLOSE or (message == WM_ENDSESSION and wparam):
            self._user32.DestroyWindow(window)
        elif message == WM_DESTROY:
            self._notify(NIM_DELETE)
            self._user32.PostQuitMessage(0)
        else:
            return self._user32.DefWindowProcW(window, message, wparam, lparam)
        return 0
