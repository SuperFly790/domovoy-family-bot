from aiogram import BaseMiddleware
from .config import get_settings


class AllowlistMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        s=get_settings()
        user=getattr(event,'from_user',None)
        message=getattr(event,'message',None) or event
        chat=getattr(message,'chat',None)
        if not user or user.id not in s.allowed_ids:
            return None
        if not s.allow_group_chats and (not chat or chat.type!='private'):
            return None
        from .runtime import maintenance_pending
        if maintenance_pending():
            # During cutover/rollback health probation nothing may mutate SQLite.
            # Even read-looking natural language could be reclassified as a write.
            await event.answer('Домовой обновляется. Повторите действие через минуту.')
            return None
        return await handler(event,data)
