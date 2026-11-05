"""Transactional family management. Account ACL and calendar identities are separate."""
import json
import secrets
import unicodedata
from .db import connection, insert_audit_tx
from .config import get_settings

KINDS = {'person', 'child', 'adult'}

def normalize_name(value):
    if not isinstance(value, str) or any(unicodedata.category(c).startswith('C') for c in value):
        raise ValueError('Имя содержит управляющие или невидимые символы')
    name = ' '.join(unicodedata.normalize('NFKC', value).split())
    if not 1 <= len(name) <= 60 or not any(c.isalpha() for c in name):
        raise ValueError('Имя: от 1 до 60 символов, хотя бы одна буква')
    if any(c in '<>&/\\:@' for c in name):
        raise ValueError('Недопустимые символы имени')
    key = name.casefold()
    if key in {'семья', 'family', 'все', 'все дети'}:
        raise ValueError('Это общий адресат, а не человек')
    return name, key

async def people(include_archived=False):
    async with connection() as db:
        rows = await (await db.execute('SELECT * FROM people '+('' if include_archived else 'WHERE active=1 ')+'ORDER BY name_key,id')).fetchall()
        return [dict(r) for r in rows]

async def _conflict(db, key, exclude=None):
    row = await (await db.execute('SELECT id FROM people WHERE name_key=? UNION SELECT person_id FROM person_aliases WHERE alias_key=?', (key,key))).fetchall()
    if any(r[0] != exclude for r in row):
        raise ValueError('Такое имя или алиас уже существует, включая архив')

async def preview(actor, action, pid=None, value=None, kind='person', target=None):
    s=get_settings()
    if actor not in s.allowed_ids: raise PermissionError('Нет доступа')
    if action=='link' and actor not in s.admin_ids: raise PermissionError('Связь подтверждает владелец')
    if action not in {'add','rename','kind','archive','restore','alias','link','event','event_delete','event_edit'}: raise ValueError('Неизвестная операция')
    if action in {'rename','kind','archive','restore','alias','link'} and (not isinstance(pid,int) or pid<=0):raise ValueError('Неверный ID человека')
    payload=dict(action=action,pid=pid,value=value,kind=kind,target=target)
    async with connection() as db:
        if action in {'add','rename','alias'}:
            name,key=normalize_name(value);payload.update(value=name,key=key)
            await _conflict(db,key,pid if action!='add' else None)
        if action in {'add','kind'} and kind not in KINDS: raise ValueError('Неверный тип')
        if pid is not None:
            row=await (await db.execute('SELECT * FROM people WHERE id=?',(pid,))).fetchone()
            if not row: raise ValueError('Человек не найден')
            payload['before']=dict(row)
        if action=='link':
            if int(value) not in s.allowed_ids: raise ValueError('Аккаунт сначала должен быть в allowlist')
            row=await (await db.execute('SELECT person_id FROM users WHERE telegram_user_id=?',(int(value),))).fetchone()
            payload['old_link']=row[0] if row else None
        if action=='archive':
            count=await (await db.execute('SELECT (SELECT COUNT(*) FROM events WHERE person_id=?)+(SELECT COUNT(*) FROM schedule_templates WHERE person_id=?)',(pid,pid))).fetchone()
            payload['linked_records']=count[0]
            payload['linked_ids']={}
            for table in ('events','schedule_templates'):
                payload['linked_ids'][table]=[list(r) for r in await (await db.execute('SELECT id,updated_at FROM '+table+' WHERE person_id=? ORDER BY id',(pid,))).fetchall()]
            if target is not None:
                row=await (await db.execute('SELECT * FROM people WHERE id=? AND active=1',(target,))).fetchone()
                if not row or target==pid: raise ValueError('Неверный адресат переназначения')
                payload['target_revision']=row['revision']
        if action in {'event','event_edit'}:
            from datetime import date
            from .domain import validate_time
            fields=value.split('|')
            if not 2<=len(fields)<=5:raise ValueError('Формат: дата | название | начало | конец | место')
            fields=[x.strip() for x in fields]+['']*(5-len(fields))
            day,title,start,end,location=fields;date.fromisoformat(day)
            if not 1<=len(title)<=200 or len(location)>200 or any(unicodedata.category(c).startswith('C') for c in title+location):raise ValueError('Некорректное название или место')
            if not validate_time(start or None) or not validate_time(end or None) or (end and (not start or end<start)):raise ValueError('Время HH:MM, конец не раньше начала')
            payload['event_fields']=dict(day=day,title=title,start=start or None,end=end or None,location=location or None)
            payload['value']=' | '.join(fields)
        if action in {'event_delete','event_edit'}:
            event_id=int(target) if action=='event_edit' else int(value)
            row=await (await db.execute("SELECT id,title,event_date,start_time,end_time,location,updated_at FROM events WHERE id=? AND person_id IS NULL AND status='active'",(event_id,))).fetchone()
            if not row:raise ValueError('Событие не найдено')
            payload['event_before']=dict(row)
        token=secrets.token_hex(12)
        await db.execute('INSERT INTO family_actions(token,actor,payload) VALUES(?,?,?)',(token,actor,json.dumps(payload,ensure_ascii=False)))
        await db.commit()
    return token,payload

async def select_once(actor, token):
    """Explicit user selection for the separate Family -> General event writer."""
    s = get_settings()
    if actor not in s.allowed_ids:
        raise PermissionError('Нет доступа')
    async with connection() as db:
        try:
            await db.execute('BEGIN IMMEDIATE')
            row = await (await db.execute(
                "SELECT payload FROM family_actions WHERE token=? AND actor=? AND status='pending' AND created_at>=datetime('now','-30 minutes')",
                (token, actor),)).fetchone()
            if not row:
                raise ValueError('Кнопка устарела')
            payload = json.loads(row['payload'])
            if payload['action'] != 'event' or payload.get('scope'):
                raise ValueError('Период уже выбран или действие не поддерживается')
            payload['scope'] = 'ONCE'
            payload['scope_actor'] = actor
            await db.execute('UPDATE family_actions SET payload=? WHERE token=? AND actor=?',
                             (json.dumps(payload, ensure_ascii=False), token, actor))
            await db.commit()
        except Exception:
            await db.rollback()
            raise


async def confirm(actor, token, cancel=False):
    s=get_settings()
    if actor not in s.allowed_ids:raise PermissionError('Нет доступа')
    async with connection() as db:
        try:
            await db.execute('BEGIN IMMEDIATE')
            row=await (await db.execute("SELECT * FROM family_actions WHERE token=? AND actor=? AND status='pending' AND created_at>=datetime('now','-30 minutes')",(token,actor))).fetchone()
            if not row:raise ValueError('Предложение уже выполнено, устарело или принадлежит другому пользователю')
            p=json.loads(row['payload']);a=p['action'];pid=p['pid'];before=p.get('before')
            if cancel:
                await db.execute("UPDATE family_actions SET status='cancelled' WHERE token=?",(token,));await db.commit();return 'Отменено'
            if a=='link' and actor not in s.admin_ids:raise PermissionError('Требуется владелец')
            if a=='event' and (p.get('scope') != 'ONCE' or p.get('scope_actor') != actor):
                raise ValueError('SCOPE_REQUIRED: выберите «Только эту дату»')
            if before:
                current=await (await db.execute('SELECT * FROM people WHERE id=?',(pid,))).fetchone()
                if not current or dict(current)!=before:raise ValueError('Состав семьи изменился; откройте новое подтверждение')
            if a in {'add','rename','alias'}:await _conflict(db,p['key'],pid if a!='add' else None)
            if a=='add':
                cur=await db.execute('INSERT INTO people(name,name_key,kind) VALUES(?,?,?)',(p['value'],p['key'],p['kind']));pid=cur.lastrowid
            elif a=='rename':await db.execute('UPDATE people SET name=?,name_key=? WHERE id=?',(p['value'],p['key'],pid))
            elif a=='kind':await db.execute('UPDATE people SET kind=? WHERE id=?',(p['kind'],pid))
            elif a in {'archive','restore'}:
                if a=='archive':
                    for table,expected in p['linked_ids'].items():
                        actual=[list(r) for r in await (await db.execute('SELECT id,updated_at FROM '+table+' WHERE person_id=? ORDER BY id',(pid,))).fetchall()]
                        if actual!=expected:raise ValueError('Связанные события изменились; повторите предпросмотр')
                if a=='archive' and p['target'] is not None:
                    dest=await (await db.execute('SELECT revision FROM people WHERE id=? AND active=1',(p['target'],))).fetchone()
                    if not dest or dest[0]!=p['target_revision']:raise ValueError('Адресат изменился')
                    for table in ('events','schedule_templates'):
                        await db.execute('UPDATE '+table+' SET person_id=? WHERE person_id=?',(p['target'],pid))
                await db.execute('UPDATE people SET active=? WHERE id=?',(int(a=='restore'),pid))
            elif a=='alias':await db.execute('INSERT INTO person_aliases(alias_key,alias,person_id) VALUES(?,?,?)',(p['key'],p['value'],pid))
            elif a=='link':
                cur=await (await db.execute('SELECT person_id FROM users WHERE telegram_user_id=?',(int(p['value']),))).fetchone()
                if not cur or cur[0]!=p['old_link']:raise ValueError('Привязка изменилась')
                await db.execute('UPDATE users SET person_id=? WHERE telegram_user_id=?',(pid,int(p['value'])))
            elif a=='event':
                f=p['event_fields']
                cur=await db.execute("INSERT INTO events(person_id,category,category_key,title,event_date,start_time,end_time,location,timezone,source) VALUES(NULL,'Семья','family',?,?,?,?,?,?,'family_ui')",(f['title'],f['day'],f['start'],f['end'],f['location'],s.family_timezone));pid=cur.lastrowid
            elif a=='event_edit':
                f=p['event_fields'];old=p['event_before']
                current=await (await db.execute("SELECT id,title,event_date,start_time,end_time,location,updated_at FROM events WHERE id=? AND person_id IS NULL AND status='active'",(old['id'],))).fetchone()
                if not current or dict(current)!=old:raise ValueError('Событие изменилось; повторите предпросмотр')
                await db.execute("UPDATE events SET title=?,event_date=?,start_time=?,end_time=?,location=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",(f['title'],f['day'],f['start'],f['end'],f['location'],old['id']))
                pid=old['id']
            elif a=='event_delete':
                old=p['event_before']
                current=await (await db.execute("SELECT id,title,event_date,start_time,end_time,location,updated_at FROM events WHERE id=? AND person_id IS NULL AND status='active'",(old['id'],))).fetchone()
                if not current or dict(current)!=old:raise ValueError('Событие изменилось; повторите предпросмотр')
                cur=await db.execute("UPDATE events SET status='deleted',deleted_at=CURRENT_TIMESTAMP WHERE id=? AND person_id IS NULL AND status='active'",(int(p['value']),))
                if cur.rowcount!=1:raise ValueError('Событие уже изменено')
                pid=int(p['value'])
            if not a.startswith('event'):await db.execute('UPDATE people SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(pid,))
            await insert_audit_tx(db,actor,'family_'+a,'event' if a.startswith('event') else 'person',pid,p,before=before or p.get('event_before'))
            await db.execute("UPDATE family_actions SET status='applied' WHERE token=?",(token,));await db.commit()
            return 'Сохранено'
        except BaseException:
            await db.rollback();raise

async def labels():
    async with connection() as db:
        rows=await (await db.execute('SELECT name FROM people WHERE active=1 UNION SELECT a.alias FROM person_aliases a JOIN people p ON p.id=a.person_id WHERE p.active=1')).fetchall()
    return [r[0] for r in rows]
