"""Fail-closed release scanner for secrets, private keys and runtime artifacts."""
from pathlib import Path
import os
import re

SKIP={'.git','.venv','__pycache__','.pytest_cache'}
FORBIDDEN_DIRS={'shared','backups','logs','data','attachments','secrets','.ssh'}
FORBIDDEN_NAMES={'.env','id_rsa','id_ed25519','github_domovoy'}
FORBIDDEN_SUFFIXES={'.db','.sqlite','.sqlite3','.log','.pem','.key','.p12','.pfx','.kdbx','.bak'}
TOKENS={
    'telegram':r'\b\d{8,12}:[A-Za-z0-9_-]{30,}\b',
    'google':r'\bAIza[A-Za-z0-9_-]{35}\b',
    'api_key':r'\bsk-[A-Za-z0-9_-]{24,}\b',
    'github':r'\b(?:gh[pousr]_[A-Za-z0-9_]{30,}|github_pat_[A-Za-z0-9_]{22,})\b',
    'aws':r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b',
    'private_key':r'-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----',
    'credential_url':r'(?i)https?://[^\s/:@]+:[^\s/@]+@[^\s]+',
    'private_upstream':r'(?i)domovoy'+r'-updates',
}
COMPILED={key:re.compile(value) for key,value in TOKENS.items()}

def guard(root:Path)->None:
    failures=[]
    for p in root.rglob('*'):
        rel=p.relative_to(root)
        if any(part in SKIP for part in rel.parts):continue
        if p.is_symlink():
            failures.append((rel.as_posix(),'symlink'));continue
        if not p.is_file():continue
        name=p.name.lower()
        if (any(part.lower() in FORBIDDEN_DIRS for part in rel.parts[:-1])
            or (name.startswith('.env') and rel.as_posix()!='.env.example')
            or name in FORBIDDEN_NAMES or name.startswith('id_ed25519')
            or name.endswith(('-wal','-shm')) or p.suffix.lower() in FORBIDDEN_SUFFIXES):
            failures.append((rel.as_posix(),'runtime_or_key_file'));continue
        try: contents=p.read_text(encoding='utf-8-sig')
        except UnicodeError:
            failures.append((rel.as_posix(),'binary_or_unreadable'));continue
        for label,pattern in COMPILED.items():
            if pattern.search(contents):failures.append((rel.as_posix(),label))
    denylist_path=os.environ.get('DOMOVOY_PRIVATE_DENYLIST_FILE','').strip()
    if denylist_path:
        denylist=Path(denylist_path).resolve(strict=True)
        if denylist.is_relative_to(root.resolve()):
            raise RuntimeError('PRIVATE_DENYLIST_MUST_BE_OUTSIDE_SOURCE')
        words=[x.strip() for x in denylist.read_text(encoding='utf-8').splitlines()
               if x.strip() and not x.lstrip().startswith('#')]
        for p in root.rglob('*'):
            if not p.is_file() or any(part in SKIP for part in p.relative_to(root).parts):continue
            try: contents=p.read_text(encoding='utf-8-sig').casefold()
            except UnicodeError:continue
            if any(word.casefold() in contents for word in words):
                failures.append((p.relative_to(root).as_posix(),'private_denylist'))
    if failures:raise RuntimeError('REPO_GUARD_FAILED: '+str(sorted(set(failures))))
    print('REPO_GUARD=PASS')

if __name__=='__main__':guard(Path(__file__).resolve().parents[1])
