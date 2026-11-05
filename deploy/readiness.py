"""Liveness never requires equality between Windows venv redirector and worker PIDs."""
import os

def alive(pid):
    if not isinstance(pid,int) or pid<=0:return False
    if os.name!='nt':
        try:os.kill(pid,0);return True
        except OSError:return False
    import ctypes
    from ctypes import wintypes
    api=ctypes.WinDLL('kernel32',use_last_error=True)
    api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];api.OpenProcess.restype=wintypes.HANDLE
    api.GetExitCodeProcess.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
    api.CloseHandle.argtypes=[wintypes.HANDLE]
    h=api.OpenProcess(0x1000,False,pid)
    if not h:return False
    try:
        code=wintypes.DWORD()
        return bool(api.GetExitCodeProcess(h,ctypes.byref(code)) and code.value==259)
    finally:api.CloseHandle(h)
