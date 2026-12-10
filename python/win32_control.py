"""Free native Windows user-mode scheduling primitives via ctypes (no admin or paid APIs required)."""

import ctypes
import os

PROCESS_SET_QUOTA = 0x0100
PROCESS_SET_INFORMATION = 0x0200
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

PROCESS_MEMORY_PRIORITY_INFO = 0
PROCESS_POWER_THROTTLING_INFO = 4
PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1

MEMORY_PRIORITY_VERY_LOW = 1
MEMORY_PRIORITY_LOW = 2
MEMORY_PRIORITY_MEDIUM = 3
MEMORY_PRIORITY_BELOW_NORMAL = 4
MEMORY_PRIORITY_NORMAL = 5

MEMORY_PRIORITY_LABELS = {
    1: "极低 (1)",
    2: "低 (2)",
    3: "较低 (3)",
    4: "中低 (4)",
    5: "正常 (5)",
}


class _MemoryPriorityInfo(ctypes.Structure):
    _fields_ = [("MemoryPriority", ctypes.c_ulong)]


class _PowerThrottlingState(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_ulong),
        ("ControlMask", ctypes.c_ulong),
        ("StateMask", ctypes.c_ulong),
    ]


_kernel32 = None
_psapi = None
if os.name == "nt":
    try:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _psapi = ctypes.WinDLL("psapi", use_last_error=True)
    except OSError:
        _kernel32 = None
        _psapi = None


def supported() -> bool:
    return _kernel32 is not None and _psapi is not None


def _open_process(pid: int, access: int):
    if _kernel32 is None:
        return None
    handle = _kernel32.OpenProcess(access, False, int(pid))
    return handle or None


def _close_handle(handle) -> None:
    if handle and _kernel32 is not None:
        _kernel32.CloseHandle(handle)


def get_memory_priority(pid: int) -> int | None:
    handle = _open_process(pid, PROCESS_QUERY_LIMITED_INFORMATION)
    if not handle:
        return None
    try:
        info = _MemoryPriorityInfo(0)
        ok = _kernel32.GetProcessInformation(
            handle, PROCESS_MEMORY_PRIORITY_INFO, ctypes.byref(info), ctypes.sizeof(info)
        )
        return int(info.MemoryPriority) if ok else None
    except OSError:
        return None
    finally:
        _close_handle(handle)


def set_memory_priority(pid: int, level: int) -> bool:
    if not (1 <= int(level) <= 5):
        return False
    handle = _open_process(pid, PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION)
    if not handle:
        return False
    try:
        info = _MemoryPriorityInfo(int(level))
        ok = _kernel32.SetProcessInformation(
            handle, PROCESS_MEMORY_PRIORITY_INFO, ctypes.byref(info), ctypes.sizeof(info)
        )
        return bool(ok)
    except OSError:
        return False
    finally:
        _close_handle(handle)


def trim_working_set(pid: int) -> bool:
    """Ask Windows memory manager to trim cold resident pages (RSS) from a managed process."""
    if _psapi is None:
        return False
    handle = _open_process(pid, PROCESS_SET_QUOTA | PROCESS_QUERY_INFORMATION)
    if not handle:
        return False
    try:
        return bool(_psapi.EmptyWorkingSet(handle))
    except OSError:
        return False
    finally:
        _close_handle(handle)


def set_eco_qos(pid: int, enabled: bool) -> bool:
    """Toggle Windows 11 Efficiency Mode (EcoQoS) for a managed process."""
    handle = _open_process(pid, PROCESS_SET_INFORMATION)
    if not handle:
        return False
    try:
        state = _PowerThrottlingState(
            PROCESS_POWER_THROTTLING_CURRENT_VERSION,
            PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
            PROCESS_POWER_THROTTLING_EXECUTION_SPEED if enabled else 0,
        )
        ok = _kernel32.SetProcessInformation(
            handle, PROCESS_POWER_THROTTLING_INFO, ctypes.byref(state), ctypes.sizeof(state)
        )
        return bool(ok)
    except OSError:
        return False
    finally:
        _close_handle(handle)
