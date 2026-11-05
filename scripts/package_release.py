"""Maintain committed content manifest; package only its listed source files."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

SKIP={'.git','.venv','__pycache__','.pytest_cache','dist','logs','data'}
SENSITIVE_DIRS={'shared','backups','.ssh','secrets'}
SENSITIVE_NAMES={'.env','github_domovoy','id_ed25519','id_rsa'}
SENSITIVE_EXT={'.db','.sqlite','.sqlite3','.pem','.key','.p12','.pfx'}

def _sensitive(rel):
    parts=[part.lower() for part in rel.parts]
    name=parts[-1]
    return (any(part in SENSITIVE_DIRS for part in parts)
            # Only the root-level, public template is permitted.  Any other
            # *.env / *.env.* file may contain credentials and must abort.
            or ('.env' in name and rel.as_posix() != '.env.example')
            or name in SENSITIVE_NAMES
            or name.startswith('id_ed25519')
            or name.endswith(('-wal','-shm'))
            or Path(name).suffix.lower() in SENSITIVE_EXT)

def files(root):
    found=[]
    for p in root.rglob('*'):
        rel=p.relative_to(root)
        if any(part in SKIP for part in rel.parts):
            continue
        if p.is_symlink():
            raise RuntimeError('RELEASE_SYMLINK_FORBIDDEN: '+rel.as_posix())
        if not p.is_file():
            continue
        if _sensitive(rel):
            raise RuntimeError('RELEASE_SENSITIVE_FILE: '+rel.as_posix())
        if p.name!='release-manifest.json':
            found.append(p)
    return sorted(found)


def manifest(root):
    return {'version':(root/'VERSION').read_text().strip(),'source_commit':'PUBLIC_PREVIEW_0_1_0_SOURCE_RECONSTRUCTED',
            'python':'3.12.x x64','schema_version':4,'updater_protocol':1,'channels':['experimental'],
            'files':{p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files(root)}}


def main():
    p=argparse.ArgumentParser();p.add_argument('--write-manifest',action='store_true');p.add_argument('--check',action='store_true');p.add_argument('--output');a=p.parse_args()
    root=Path(__file__).resolve().parents[1];m=manifest(root)
    if a.write_manifest:(root/'release-manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    if a.check:
        if json.loads((root/'release-manifest.json').read_text())!=m:raise SystemExit('MANIFEST_STALE')
        print('MANIFEST=PASS')
    if a.output:
        out=Path(a.output);out.parent.mkdir(parents=True,exist_ok=True)
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
            for f in files(root)+[root/'release-manifest.json']:z.write(f,f.relative_to(root).as_posix())
        out.with_suffix(out.suffix+'.sha256').write_text(hashlib.sha256(out.read_bytes()).hexdigest()+'  '+out.name+'\n')


if __name__=='__main__':main()
