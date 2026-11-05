import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.env=patch.dict(os.environ,{'BOT_TOKEN':'123456:TEST_TOKEN','ADMIN_USER_ID':'1001','ALLOWED_USER_IDS':'1001,1002','DATABASE_PATH':str(Path(self.tmp.name)/'test.db'),'ATTACHMENTS_DIR':str(Path(self.tmp.name)/'attachments'),'DOMOVOY_ENV_FILE':str(Path(self.tmp.name)/'none'),'AI_PROVIDER':'ollama'})
        self.env.start();self.addCleanup(self.env.stop)
        from app.config import get_settings
        get_settings.cache_clear();self.addCleanup(get_settings.cache_clear)
        from app.ops import initialize
        await initialize()
    async def test_migration_idempotence_and_seed(self):
        from app.ops import initialize
        from app.db import connection
        await initialize()
        async with connection() as db:
            self.assertEqual((await (await db.execute('SELECT MAX(version) FROM schema_version')).fetchone())[0],4)
            self.assertEqual((await (await db.execute('SELECT COUNT(*) FROM people')).fetchone())[0],0)
            self.assertEqual((await (await db.execute('PRAGMA integrity_check')).fetchone())[0],'ok')
    async def test_future_schema_fails_without_changes(self):
        from app.db import connection,init_db
        async with connection() as db:await db.execute('INSERT INTO schema_version(version) VALUES(999)');await db.commit()
        with self.assertRaises(RuntimeError):await init_db()
    async def test_notification_claim_retry_bounded(self):
        from app.notifications import claim_notification,mark_notification_failed,mark_notification_sent
        from app.db import connection
        async def claim():return await claim_notification(1001,notification_type='digest',dedupe_key='digest:test')
        self.assertTrue(await claim());self.assertFalse(await claim())
        await mark_notification_failed(1001,'digest:test','secret exception')
        self.assertFalse(await claim())
        for _ in range(4):
            async with connection() as db:await db.execute("UPDATE notification_deliveries SET attempted_at=datetime('now','-1 hour')");await db.commit()
            self.assertTrue(await claim())
        async with connection() as db:await db.execute("UPDATE notification_deliveries SET attempted_at=datetime('now','-1 hour')");await db.commit()
        self.assertFalse(await claim())
        await mark_notification_sent(1001,'digest:test');self.assertFalse(await claim())
    async def test_provider_switch_admin_only_even_with_equal_family_access(self):
        from app.ai_providers import switch_runtime_provider, reset_runtime_provider, ProviderStatus
        from app.db import get_runtime_setting
        # Shared family access must not confer global AI provider permissions.
        for uid in (1002,999):
            with self.assertRaises(PermissionError):
                await switch_runtime_provider('deepseek', actor_user_id=uid)
            with self.assertRaises(PermissionError):
                await reset_runtime_provider(actor_user_id=uid)
        # Admin can use provider controls (unreachable providers do not switch).
        with patch('app.ai_providers.provider_status', new=AsyncMock(return_value=ProviderStatus('deepseek', True, False, 'model'))):
            status = await switch_runtime_provider('deepseek', actor_user_id=1001)
            self.assertFalse(status.reachable)
        self.assertIsNone(await get_runtime_setting('active_ai_provider'))
        await reset_runtime_provider(actor_user_id=1001)
        from app.config import get_settings
        # Disabling parity must not alter the administrator boundary.
        with patch.dict(os.environ, {'FAMILY_EQUAL_ACCESS': 'false'}):
            get_settings.cache_clear()
            with self.assertRaises(PermissionError):
                await switch_runtime_provider('deepseek', actor_user_id=1002)
            with self.assertRaises(PermissionError):
                await reset_runtime_provider(actor_user_id=1002)
        get_settings.cache_clear()
    async def test_unavailable_provider_does_not_switch(self):
        from app.ai_providers import switch_runtime_provider,ProviderStatus
        from app.db import get_runtime_setting
        with patch('app.ai_providers.provider_status',new=AsyncMock(return_value=ProviderStatus('deepseek',True,False,'model'))):
            result=await switch_runtime_provider('deepseek',actor_user_id=1001)
            self.assertFalse(result.reachable)
        self.assertIsNone(await get_runtime_setting('active_ai_provider'))
    async def test_allowlist_rejects_before_handler(self):
        from app.security import AllowlistMiddleware
        handler=AsyncMock()
        user=type('User',(),{'id':999})()
        event=type('Event',(),{'from_user':user,'chat':type('Chat',(),{'type':'private'})()})()
        await AllowlistMiddleware()(handler,event,{})
        handler.assert_not_awaited()
    async def test_group_rejected(self):
        from app.security import AllowlistMiddleware
        handler=AsyncMock();event=type('Event',(),{'from_user':type('User',(),{'id':1001})(),'chat':type('Chat',(),{'type':'group'})()})()
        await AllowlistMiddleware()(handler,event,{});handler.assert_not_awaited()
    async def test_secrets_redacted(self):
        from app.runtime import redact
        self.assertNotIn('123456:TEST_TOKEN',redact('error token=123456:TEST_TOKEN'))
    async def test_unknown_provider_not_silent_fallback(self):
        from app.config import Settings
        with self.assertRaises(ValueError):Settings(AI_PROVIDER='typo')
    async def test_probation_blocks_handler_before_mutation(self):
        from app.security import AllowlistMiddleware
        from deploy.common import atomic_json
        handler=AsyncMock()
        class Event:
            from_user=type('User',(),{'id':1001})()
            chat=type('Chat',(),{'type':'private'})()
            answer=AsyncMock()
        root=Path(self.tmp.name)/'installation'
        atomic_json(root/'shared/state/transaction.json',{'phase':'starting'})
        with patch.dict(os.environ,{'DOMOVOY_ROOT':str(root)}):
            await AllowlistMiddleware()(handler,Event(),{})
        handler.assert_not_awaited();Event.answer.assert_awaited_once()
