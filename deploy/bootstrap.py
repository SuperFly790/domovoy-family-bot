"""Verify access to the public source repository over HTTPS."""
import argparse
from pathlib import Path
import os
import shutil
import sys
from deploy.common import Lock, atomic_bytes, read_json
from deploy.engine import Engine, run


def main():
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--uninstall',action='store_true');a=p.parse_args()
    e=Engine(a.root)
    with Lock(e.root/'locks/maintenance.lock'):
        if a.uninstall:
            for name in ('Domovoy.Bot','Domovoy.AutoUpdate','Domovoy.DailyBackup'):
                run(['schtasks.exe','/Delete','/TN',name,'/F'])
            for name in ('releases','repo','staging'):
                path=e.root/name
                if path.exists(): shutil.rmtree(path)
            if input('Удалить семейную базу и вложения? Введите DELETE DATA: ')=='DELETE DATA': shutil.rmtree(e.shared/'data')
            if input('Удалить резервные копии? Введите DELETE BACKUPS: ')=='DELETE BACKUPS': shutil.rmtree(e.shared/'backups')
            for name in ('active_release.json','previous.json','transaction.json','process.json','ready.json','failed.json','update_state.json','stop'):
                (e.state/name).unlink(missing_ok=True)
            (e.root/'launcher/install.json').unlink(missing_ok=True)
            return
        from deploy.engine import REPOSITORY
        e.git('ls-remote', REPOSITORY, 'HEAD')
        print('GITHUB_READ=PASS')


if __name__=='__main__':
    try: main()
    except Exception as exc:
        print('BOOTSTRAP_FAIL:'+type(exc).__name__,file=sys.stderr);sys.exit(1)
