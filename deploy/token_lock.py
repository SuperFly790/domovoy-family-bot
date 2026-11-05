"""Machine-wide token singleton for clean installations; token is never logged."""
from contextlib import contextmanager
import hashlib,os

@contextmanager
def token_lock(token):
    if os.name!='nt':
        yield;return
    import ctypes
    from ctypes import wintypes
    api=ctypes.WinDLL('kernel32',use_last_error=True)
    api.CreateMutexW.argtypes=[ctypes.c_void_p,wintypes.BOOL,wintypes.LPCWSTR];api.CreateMutexW.restype=wintypes.HANDLE
    api.ReleaseMutex.argtypes=[wintypes.HANDLE];api.CloseHandle.argtypes=[wintypes.HANDLE]
    name='Global\\DomovoyToken_'+hashlib.sha256(token.encode()).hexdigest()
    handle=api.CreateMutexW(None,True,name);error=ctypes.get_last_error()
    if not handle:raise RuntimeError('TOKEN_MUTEX_UNAVAILABLE')
    if error==183:
        api.CloseHandle(handle);raise RuntimeError('TOKEN_ALREADY_RUNNING')
    try:yield
    finally:api.ReleaseMutex(handle);api.CloseHandle(handle)
