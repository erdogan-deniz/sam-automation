"""Win32 API утилиты для работы с процессами и окнами SAM.

Низкоуровневый слой — только ctypes, никаких pywinauto-зависимостей.
Используется из app.sam.launcher для обнаружения/завершения SAM.Game.exe
и управления modal-диалогами SAM.Picker.exe.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import time

log = logging.getLogger("sam_automation")

# ---------------------------------------------------------------------------
#  Win32 дескрипторы и константы
# ---------------------------------------------------------------------------

_kernel32 = ctypes.windll.kernel32
_user32 = ctypes.windll.user32

# HANDLE на 64-битной Windows шире 32 бит. Без явного restype ctypes трактует
# возврат как c_int и ОБРЕЗАЕТ дескриптор — тогда snap/handle указывают не туда,
# а Process32First/CloseHandle/TerminateProcess работают по битому значению.
# Та же ловушка у ЛЮБОГО ctypes-вызова, возвращающего pointer-sized HANDLE:
# лечится явным restype=wintypes.HANDLE.
_kernel32.CreateToolhelp32Snapshot.restype = ctypes.wintypes.HANDLE
_kernel32.OpenProcess.restype = ctypes.wintypes.HANDLE

# INVALID_HANDLE_VALUE = (HANDLE)(-1); с restype=HANDLE возврат — беззнаковое
# pointer-sized значение, поэтому сравнивать надо с ним, а не с сырым -1.
_INVALID_HANDLE = ctypes.wintypes.HANDLE(-1).value

_TH32CS_SNAPPROCESS = 0x00000002
_GW_ENABLEDPOPUP = 6
_WM_CLOSE = 0x0010
_WNDENUMPROC = ctypes.WINFUNCTYPE(
    ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM
)


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.wintypes.DWORD),
        ("cntUsage", ctypes.wintypes.DWORD),
        ("th32ProcessID", ctypes.wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", ctypes.wintypes.DWORD),
        ("cntThreads", ctypes.wintypes.DWORD),
        ("th32ParentProcessID", ctypes.wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("szExeFile", ctypes.c_char * 260),
    ]


# ---------------------------------------------------------------------------
#  Управление процессами
# ---------------------------------------------------------------------------


def _get_sam_game_pids() -> set[int]:
    """PID всех SAM.Game.exe — через Win32 API (<1мс вместо ~100мс tasklist)."""
    snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE:
        return set()
    pe = _PROCESSENTRY32()
    pe.dwSize = ctypes.sizeof(pe)
    pids: set[int] = set()
    try:
        if _kernel32.Process32First(snap, ctypes.byref(pe)):
            while True:
                if pe.szExeFile.lower() == b"sam.game.exe":
                    pids.add(pe.th32ProcessID)
                if not _kernel32.Process32Next(snap, ctypes.byref(pe)):
                    break
    finally:
        _kernel32.CloseHandle(snap)
    return pids


def _kill_pid(pid: int) -> None:
    """Убивает процесс по PID через Win32 API и ждёт завершения."""
    PROCESS_TERMINATE = 0x0001
    SYNCHRONIZE = 0x00100000
    handle = _kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
    if handle:
        _kernel32.TerminateProcess(handle, 1)
        _kernel32.WaitForSingleObject(handle, 500)  # ждём до 500мс
        _kernel32.CloseHandle(handle)


# ---------------------------------------------------------------------------
#  Управление окнами
# ---------------------------------------------------------------------------


def _is_window_enabled(hwnd: int) -> bool:
    """Проверяет, не заблокировано ли окно (например, modal-диалогом)."""
    return bool(_user32.IsWindowEnabled(hwnd))


def _click_first_button(hwnd: int) -> bool:
    """Находит первую кнопку-потомок окна и кликает через BM_CLICK (без захвата фокуса)."""
    found: list[int] = []
    buf = ctypes.create_unicode_buffer(64)

    def _cb(child: int, _: int) -> bool:
        _user32.GetClassNameW(child, buf, 64)
        if "button" in buf.value.lower():
            found.append(child)
        return True

    _user32.EnumChildWindows(hwnd, _WNDENUMPROC(_cb), 0)
    if found:
        _user32.SendMessageW(found[0], 0x00F5, 0, 0)  # BM_CLICK
        log.debug("BM_CLICK → hwnd=%d (кнопка=%d)", hwnd, found[0])
        return True
    return False


def _find_picker_dialog(picker_pid: int, main_hwnd: int) -> int:
    """Ищет любое видимое top-level окно процесса Picker, кроме главного."""
    found: list[int] = []
    pid_buf = ctypes.wintypes.DWORD()

    def _cb(hwnd: int, _: int) -> bool:
        if _user32.IsWindowVisible(hwnd) and hwnd != main_hwnd:
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_buf))
            if pid_buf.value == picker_pid:
                found.append(hwnd)
        return True

    _user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    if found:
        log.debug("EnumWindows нашёл окна Picker: %s", found)
    return found[0] if found else 0


def _find_message_box(pid: int) -> int:
    """Видимое окно-сообщение (класс #32770) процесса, иначе 0.

    Живьём 22.10.2026 у SAM.Game есть и другие видимые top-level окна без
    заголовка и текста — их не трогаем.
    """
    found: list[int] = []
    pid_buf = ctypes.wintypes.DWORD()
    cls = ctypes.create_unicode_buffer(16)

    def _cb(hwnd: int, _: int) -> bool:
        if _user32.IsWindowVisible(hwnd):
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_buf))
            if pid_buf.value == pid:
                _user32.GetClassNameW(hwnd, cls, 16)
                if cls.value == "#32770":
                    found.append(hwnd)
        return True

    _user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    return found[0] if found else 0


def _take_dialog(pid: int) -> tuple[str, str] | None:
    """Читает окно-сообщение процесса (заголовок, текст) и закрывает его."""
    box = _find_message_box(pid)
    if not box:
        return None
    title, text = _window_title(box), _dialog_text(box)
    _click_first_button(box)
    return title, text


def _foreground_pid() -> int:
    """PID процесса, чьё окно сейчас на переднем плане (0 — нет такого)."""
    pid_buf = ctypes.wintypes.DWORD()
    _user32.GetWindowThreadProcessId(
        _user32.GetForegroundWindow(), ctypes.byref(pid_buf)
    )
    return int(pid_buf.value)


def _has_error_window(pid: int) -> bool:
    """True если у процесса есть видимое top-level окно с заголовком 'Error'.

    SAM.Game.exe показывает modal 'Error' при неудаче подключения к Steam
    ('failed to connect to global user').
    """
    found: list[int] = []
    pid_buf = ctypes.wintypes.DWORD()
    title = ctypes.create_unicode_buffer(64)

    def _cb(hwnd: int, _: int) -> bool:
        if _user32.IsWindowVisible(hwnd):
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_buf))
            if pid_buf.value == pid:
                _user32.GetWindowTextW(hwnd, title, 64)
                if title.value == "Error":
                    found.append(hwnd)
        return True

    _user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    return bool(found)


def _close_picker_modal(
    picker_hwnd: int, picker_pid: int, wait_timeout: float = 3.0
) -> str | None:
    """Ищет и закрывает modal dialog Picker. Возвращает его текст или None.

    None — диалога нет; "" — диалог без текста.

    Сначала жмёт первую кнопку диалога; если Picker за wait_timeout не ожил,
    шлёт диалогу WM_CLOSE и ждёт ещё столько же. Ожил ли Picker в итоге,
    вызывающий проверяет сам (_is_window_enabled).
    """
    popup = _user32.GetWindow(picker_hwnd, _GW_ENABLEDPOPUP)
    if not popup or popup == picker_hwnd:
        popup = _find_picker_dialog(picker_pid, picker_hwnd)
    if not popup:
        return None
    text = _dialog_text(popup)
    log.info(
        "Диалог SAM: «%s» — %s", _window_title(popup), text or "без текста"
    )
    _click_first_button(popup)
    if _wait_enabled(picker_hwnd, wait_timeout):
        return text
    log.warning("Диалог SAM не закрылся кнопкой — закрываю WM_CLOSE")
    _user32.PostMessageW(popup, _WM_CLOSE, 0, 0)
    _wait_enabled(picker_hwnd, wait_timeout)
    return text


def _wait_enabled(hwnd: int, timeout: float) -> bool:
    """Ждёт до timeout секунд, пока окно снова станет enabled."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.05)
        if _is_window_enabled(hwnd):
            return True
    return False


def _dialog_text(hwnd: int) -> str:
    """Текст диалога: Static-дети окна (у Win32 MessageBox текст там)."""
    texts: list[str] = []
    buf = ctypes.create_unicode_buffer(1024)

    def _cb(child: int, _: int) -> bool:
        _user32.GetClassNameW(child, buf, 1024)
        if buf.value.lower() == "static":
            _user32.GetWindowTextW(child, buf, 1024)
            if buf.value.strip():
                texts.append(buf.value.strip())
        return True

    _user32.EnumChildWindows(hwnd, _WNDENUMPROC(_cb), 0)
    return " ".join(texts)


def _window_title(hwnd: int) -> str:
    """Заголовок окна (для лога диалогов SAM)."""
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def belongs_to(pid: int, parents: set[int]) -> bool:
    import psutil

    try:
        return psutil.Process(pid).ppid() in parents
    except psutil.Error:
        return False
