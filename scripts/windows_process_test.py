"""CI-only Windows process/byte-lock integration with a local fake application.
Does not contact Telegram, register tasks, or require administrator.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from deploy.common import atomic_json, atomic_bytes, Lock, read_json
from deploy.engine import Engine


def main():
    if os.name!='nt':raise SystemExit('WINDOWS_REQUIRED')
    with tempfile.TemporaryDirectory(prefix='domovoy_process_') as td:
        e=Engine(td);e.layout()
        item={'id':'v0.4.0_'+'a'*12,'version':'0.4.0','commit':'a'*40}
        dest=e.release(item);dest.mkdir()
        subprocess.run([sys.executable,'-m','venv',str(dest/'.venv')],check=True)
        app=dest/'app';app.mkdir();(app/'__init__.py').write_text('')
        (app/'service.py').write_text('import time\ntime.sleep(120)\n')
        atomic_json(e.pointer,item)
        proc=subprocess.Popen([sys.executable,'-m','deploy.engine','--root',td,'run'])
        try:
            limit=time.monotonic()+20
            while not (e.state/'process.json').exists():
                if time.monotonic()>limit:raise RuntimeError('launcher did not start')
                time.sleep(.1)
            with_error=False
            try:
                with Lock(e.root/'locks/launcher.lock'): pass
            except RuntimeError: with_error=True
            assert with_error
            atomic_bytes(e.state/'stop',b'stop')
            proc.wait(timeout=25)
            assert proc.returncode==0
            with Lock(e.root/'locks/launcher.lock'):pass
            # Kill supervisor abruptly; its kill-on-close Job must kill the bot.
            (e.state/'stop').unlink()
            (e.state/'process.json').unlink()
            proc=subprocess.Popen([sys.executable,'-m','deploy.engine','--root',td,'run'])
            limit=time.monotonic()+20
            while not (e.state/'process.json').exists():
                if time.monotonic()>limit:raise RuntimeError('second launch failed')
                time.sleep(.1)
            child=read_json(e.state/'process.json')['pid']
            import ctypes
            from ctypes import wintypes
            api=ctypes.WinDLL('kernel32',use_last_error=True)
            api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];api.OpenProcess.restype=wintypes.HANDLE
            api.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
            api.CloseHandle.argtypes=[wintypes.HANDLE]
            handle=api.OpenProcess(0x00100000,False,child)
            proc.kill();proc.wait(timeout=10)
            if handle:
                try: assert api.WaitForSingleObject(handle,10000)==0, 'orphan child remained'
                finally: api.CloseHandle(handle)
        finally:
            if proc.poll() is None:proc.kill();proc.wait()
    print('WINDOWS_PROCESS_INTEGRATION=PASS')


if __name__=='__main__':main()
