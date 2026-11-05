"""Database-backed family UI. Every write has a stored preview and single-use confirmation."""
import html
from aiogram import Router, F
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton as B, InlineKeyboardMarkup as K
from . import family as service
from .config import get_settings

router=Router(name='family_management')
class Form(StatesGroup):
    value=State()
    kind=State()

LABELS={'person':'Человек','child':'Ребёнок','adult':'Взрослый'}
def keyboard(rows):return K(inline_keyboard=[[B(text=t,callback_data=d) for t,d in row] for row in rows])
def kind_keyboard():return keyboard([[(label,'fm:kind:'+key)] for key,label in LABELS.items()])

async def show(message,page=0):
    rows=await service.people(True)
    buttons=[[('➕ Добавить','fm:add')],[('👨‍👩‍👧‍👦 Общее событие','fm:event')],[('📅 Общие события','fm:events')]]
    for p in rows[page*15:(page+1)*15]:
        buttons.append([( ('🗄 ' if not p['active'] else '')+p['name']+' · '+LABELS.get(p['kind'],'Человек'), 'fm:person:'+str(p['id']))])
    if page:buttons.append([('← Предыдущие','fm:page:'+str(page-1))])
    if len(rows)>(page+1)*15:buttons.append([('Следующие →','fm:page:'+str(page+1))])
    buttons.append([('Назад','fm:back')])
    await message.answer('👥 Состав семьи'+(' пуст. Добавьте первого человека.' if not rows else '\nВыберите человека.'),reply_markup=keyboard(buttons))

@router.message(Command('family','family_manage'))
@router.message(F.text.func(lambda t: isinstance(t, str) and t.strip().casefold() == 'семья'))
async def entry(message,state:FSMContext):
    await state.clear();await show(message)

async def present(message,uid,data,state):
    try:
        token,p=await service.preview(uid,**data)
    except (ValueError,PermissionError) as exc:
        await message.answer(html.escape(str(exc)));return False
    title={'add':'Добавить','rename':'Переименовать','kind':'Изменить тип','archive':'Архивировать','restore':'Восстановить','alias':'Добавить алиас','link':'Связать Telegram','event':'Общее событие','event_delete':'Удалить общее событие','event_edit':'Изменить общее событие'}[p['action']]
    text=title+'\n'+str(p.get('before',{}).get('name',''))+'\n'+str(p.get('value') or LABELS.get(p['kind'],''))
    if p['action']=='archive':text+='\nСвязанных записей: '+str(p['linked_records'])+'\n'+('Переназначить человеку ID '+str(p['target']) if p['target'] else 'История останется у этого человека.')
    if p['action']=='event_delete':text+='\n'+str(p['event_before'])
    await state.clear()
    if p['action'] == 'event':
        await message.answer(html.escape(text) + '\n\nНа какой срок добавить?',
                             reply_markup=keyboard([[('📍 Только эту дату','fm:once:'+token)],
                                                    [('❌ Отмена','fm:no:'+token)]]))
    else:
        await message.answer(html.escape(text),reply_markup=keyboard([[('✅ Подтвердить','fm:yes:'+token),('❌ Отмена','fm:no:'+token)]]))
    return True

@router.callback_query(F.data.startswith('fm:'))
async def callback(q,state:FSMContext):
    parts=q.data.split(':');action=parts[1];uid=q.from_user.id
    try:
        if action == 'once':
            await service.select_once(uid, parts[2])
            await q.message.edit_text('📍 Только указанная дата. Без повторений. Подтвердите запись.',
                                      reply_markup=keyboard([[('✅ Подтвердить','fm:yes:'+parts[2]),
                                                              ('❌ Отмена','fm:no:'+parts[2])]]))
        elif action in {'yes','no'}:
            answer=await service.confirm(uid,parts[2],action=='no')
            await q.message.edit_text(answer);await show(q.message)
        elif action=='back':
            await state.clear();from .menu import MAIN_KB
            await q.message.answer('Главное меню',reply_markup=MAIN_KB)
        elif action=='person':
            pid=int(parts[2]);p=next((x for x in await service.people(True) if x['id']==pid),None)
            if not p:raise ValueError('Человек не найден')
            rows=[[('📅 Расписание','person:view:'+str(pid))]] if p['active'] else []
            rows += [[(label,'fm:'+act+':'+str(pid))] for label,act in [('✏️ Переименовать','rename'),('⚙️ Изменить тип','type'),('🔤 Добавить алиас','alias'),('🗄 Архивировать','archive')] if p['active']]
            if not p['active']: rows.append([('♻️ Восстановить','fm:restore:'+str(pid))])
            if uid in get_settings().admin_ids:rows.append([('🔗 Связать с Telegram','fm:link:'+str(pid))])
            rows.append([('Назад','fm:list')]);await q.message.answer(html.escape(p['name']),reply_markup=keyboard(rows))
        elif action=='list':await state.clear();await show(q.message)
        elif action=='page':await show(q.message,max(0,int(parts[2])))
        elif action=='events':
            from .db import connection
            async with connection() as db:rows=await (await db.execute("SELECT id,title,event_date FROM events WHERE person_id IS NULL AND status='active' AND deleted_at IS NULL ORDER BY event_date LIMIT 40")).fetchall()
            await q.message.answer('Общие события: выберите для удаления с подтверждением.',reply_markup=keyboard([[(r['event_date']+' '+r['title'],'fm:eventmenu:'+str(r['id']))] for r in rows]+[[('Назад','fm:list')]]))
        elif action=='eventmenu':
            await q.message.answer('Общее событие',reply_markup=keyboard([[('✏️ Изменить','fm:eventedit:'+parts[2]),('🗑 Удалить','fm:delete:'+parts[2])],[('Назад','fm:events')]]))
        elif action=='eventedit':
            await state.set_data(dict(action='event_edit',target=int(parts[2])));await state.set_state(Form.value)
            await q.message.answer('Новые дата и название: ГГГГ-ММ-ДД | Название | ЧЧ:ММ начало | ЧЧ:ММ конец | Место (последние три поля необязательны). /cancel — отмена')
        elif action=='delete':await present(q.message,uid,dict(action='event_delete',value=parts[2]),state)
        elif action=='restore':await present(q.message,uid,dict(action='restore',pid=int(parts[2])),state)
        elif action=='type':
            await state.set_state(Form.kind);await state.set_data(dict(action='kind',pid=int(parts[2])));await q.message.answer('Выберите тип',reply_markup=kind_keyboard())
        elif action=='kind':
            if await state.get_state()!=Form.kind.state:raise ValueError('Шаг устарел')
            data=await state.get_data();data['kind']=parts[2];await present(q.message,uid,data,state)
        elif action in {'add','rename','alias','link','event','archive'}:
            if action=='link' and uid not in get_settings().admin_ids:raise PermissionError('Требуется владелец')
            data=dict(action=action)
            if len(parts)>2:data['pid']=int(parts[2])
            await state.set_data(data);await state.set_state(Form.value)
            prompt={'add':'Введите имя нового человека.','rename':'Введите новое имя.','alias':'Введите явный алиас этого человека. Автоматического объединения не будет.','link':'Введите Telegram ID из списка разрешённых аккаунтов.','event':'Введите дату и название: ГГГГ-ММ-ДД | Название | ЧЧ:ММ начало | ЧЧ:ММ конец | Место (последние три поля необязательны)','archive':'Введите 0, чтобы сохранить историю у этого человека, или ID активного человека для переназначения.\n'+ '\n'.join(str(p['id'])+' — '+p['name'] for p in await service.people())}[action]
            await q.message.answer(prompt+'\n/cancel — отмена')
        await q.answer()
    except (ValueError,PermissionError,KeyError,IndexError) as exc:await q.answer(str(exc)[:180],show_alert=True)

@router.message(Command('cancel'))
async def cancel(message,state:FSMContext):await state.clear();await message.answer('Отменено')

@router.message(StateFilter(Form.value),F.text)
async def value(message,state:FSMContext):
    data=await state.get_data();a=data['action'];v=message.text.strip()
    try:
        if a in {'add','rename','alias'}:v=service.normalize_name(v)[0]
        if a=='add':
            data['value']=v;await state.set_data(data);await state.set_state(Form.kind);await message.answer('Тип человека:',reply_markup=kind_keyboard());return
        if a=='archive':data['target']=int(v) or None
        else:data['value']=v
        await present(message,message.from_user.id,data,state)
    except ValueError as exc:await message.answer(html.escape(str(exc)))
