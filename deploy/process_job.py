"""Windows kill-on-close job prevents orphan bot children on supervisor crash."""
import os


class ProcessJob:
    def __init__(self, process):
        self.handle=None
        if os.name!='nt': return
        import ctypes
        from ctypes import wintypes
        class Basic(ctypes.Structure):
            _fields_=[('ProcessTime',ctypes.c_int64),('JobTime',ctypes.c_int64),('Flags',wintypes.DWORD),
                      ('MinWS',ctypes.c_size_t),('MaxWS',ctypes.c_size_t),('Active',wintypes.DWORD),
                      ('Affinity',ctypes.c_size_t),('Priority',wintypes.DWORD),('Scheduling',wintypes.DWORD)]
        class IO(ctypes.Structure):
            _fields_=[(n,ctypes.c_uint64) for n in ('ReadOps','WriteOps','OtherOps','ReadBytes','WriteBytes','OtherBytes')]
        class Extended(ctypes.Structure):
            _fields_=[('Basic',Basic),('IO',IO),('ProcessMemory',ctypes.c_size_t),('JobMemory',ctypes.c_size_t),
                      ('PeakProcess',ctypes.c_size_t),('PeakJob',ctypes.c_size_t)]
        self.api=ctypes.WinDLL('kernel32',use_last_error=True)
        self.api.CreateJobObjectW.argtypes=[ctypes.c_void_p,wintypes.LPCWSTR];self.api.CreateJobObjectW.restype=wintypes.HANDLE
        self.api.SetInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD]
        self.api.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE]
        self.api.CloseHandle.argtypes=[wintypes.HANDLE]
        self.handle=self.api.CreateJobObjectW(None,None)
        limits=Extended();limits.Basic.Flags=0x2000
        try:
            if not self.handle or not self.api.SetInformationJobObject(self.handle,9,ctypes.byref(limits),ctypes.sizeof(limits)):
                raise OSError('JOB_SETUP_FAILED')
            if not self.api.AssignProcessToJobObject(self.handle,wintypes.HANDLE(int(process._handle))):
                raise OSError('JOB_ASSIGN_FAILED')
        except BaseException:
            process.kill();process.wait(timeout=10);self.close();raise

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle);self.handle=None


def resume_suspended(process):
    """Only called for children created with CREATE_SUSPENDED after job assignment.
    Windows native NtResumeProcess avoids losing the primary thread handle in Popen.
    Must pass the Windows gate; never used on non-Windows.
    """
    if os.name != 'nt': return
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL('ntdll')
    api.NtResumeProcess.argtypes = [wintypes.HANDLE]
    api.NtResumeProcess.restype = ctypes.c_long
    if api.NtResumeProcess(wintypes.HANDLE(int(process._handle))) != 0:
        raise OSError('PROCESS_RESUME_FAILED')
