"""Windows-only real venv redirector and suspended Job Object cleanup gate."""
import os
from pathlib import Path
import subprocess,sys,tempfile,time
from deploy.process_job import ProcessJob,resume_suspended
from deploy.readiness import alive

def main():
    if os.name!='nt':raise SystemExit('WINDOWS_GATE_NOT_RUN')
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);venv=root/'venv'
        subprocess.run([sys.executable,'-m','venv',venv],check=True)
        py=venv/'Scripts/python.exe';result=root/'worker.txt'
        child=subprocess.Popen([py,'-c','import os,time,pathlib,sys;pathlib.Path(sys.argv[1]).write_text(str(os.getpid()));time.sleep(120)',str(result)],creationflags=4)
        job=ProcessJob(child)
        try:
            if result.exists():raise RuntimeError('SUSPEND_FAILED')
            resume_suspended(child)
            deadline=time.monotonic()+15
            while not result.exists() and time.monotonic()<deadline:time.sleep(.1)
            worker=int(result.read_text())
            if not alive(worker):raise RuntimeError('WORKER_NOT_ALIVE')
            print('REDIRECTOR_PID_DIFFERS='+str(worker!=child.pid))
            job.close();child.wait(timeout=10)
            deadline=time.monotonic()+10
            while alive(worker) and time.monotonic()<deadline:time.sleep(.1)
            if alive(worker):raise RuntimeError('ORPHAN_WORKER')
        finally:
            job.close()
            if child.poll() is None:child.kill();child.wait()
    print('WINDOWS_PROCESS_GATE=PASS')
if __name__=='__main__':main()

# Real asyncio transport used by STT; no model or Telegram required.
async def asyncio_stt_gate():
    import asyncio
    from app.voice_stt import _prepare_worker, _stop_worker
    proc = await asyncio.create_subprocess_exec(
        sys.executable, '-c', 'import os,time;print(os.getpid(),flush=True);time.sleep(120)',
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        creationflags=0x08000004)
    job = None
    try:
        job = _prepare_worker(proc)
        worker = int(await asyncio.wait_for(proc.stdout.readline(), 15))
        if not alive(worker): raise RuntimeError('ASYNC_WORKER_NOT_ALIVE')
        job.close()
        await asyncio.wait_for(proc.wait(), 10)
        deadline = time.monotonic() + 10
        while alive(worker) and time.monotonic() < deadline: await asyncio.sleep(.1)
        if alive(worker): raise RuntimeError('ASYNC_ORPHAN_WORKER')
    finally:
        if job: job.close()
        await _stop_worker(proc)
    print('WINDOWS_ASYNC_STT_PROCESS_GATE=PASS')

if __name__ == '__main__':
    import asyncio
    asyncio.run(asyncio_stt_gate())
