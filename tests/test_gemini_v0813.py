"""Gemini provider contract: no real network calls or secrets."""
import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

from app.ai_providers import (
    GeminiProvider, AIResponseInvalid, AIResponseTruncated, VALID_PROVIDERS,
    provider_status, switch_runtime_provider,
)
from app.config import Settings
from scripts.configure_gemini import update_env


class GeminiProviderContract(unittest.IsolatedAsyncioTestCase):
    def test_config_default_and_valid_provider(self):
        self.assertIn('gemini', VALID_PROVIDERS)

    async def test_text_payload_no_deepseek_fields(self):
        fake = type('S', (), dict(gemini_model='gemini-3.8-flash'))()
        with patch('app.ai_providers.get_settings', return_value=fake), patch.object(GeminiProvider, '_post', new=AsyncMock(return_value={'choices':[{'finish_reason':'stop','message':{'content':'  Привет  '}}]})) as post:
            r = await GeminiProvider().chat_text('system','hi')
            self.assertEqual(r,'Привет')
            args = post.await_args.args[0]
            self.assertNotIn('thinking',args)
            self.assertEqual(args['model'],'gemini-3.8-flash')

    async def test_json_valid(self):
        fake=type('S', (), dict(gemini_model='gemini-3.8-flash'))()
        with patch('app.ai_providers.get_settings', return_value=fake), patch.object(GeminiProvider,'_post',new=AsyncMock(return_value={'choices':[{'finish_reason':'stop','message':{'content':'{"answer":true}'}}]})) as post:
            result=await GeminiProvider().chat_json('system','user',{'type':'object','properties':{'answer':{'type':'boolean'}}})
            self.assertEqual(json.loads(result),{'answer':True})
            self.assertEqual(post.await_args.args[0]['response_format']['type'],'json_object')

    async def test_json_fail_closed(self):
        for content in ('not json','[]','', 'null'):
            with self.subTest(content=content), self.assertRaises(AIResponseInvalid):
                GeminiProvider._content({'choices':[{'finish_reason':'stop','message':{'content':content}}]},structured=True)

    async def test_truncated_fail_closed(self):
        with self.assertRaises(AIResponseTruncated):
            GeminiProvider._content({'choices':[{'finish_reason':'length','message':{'content':'{}'}}]},structured=True)

    async def test_requires_consent_or_key_before_network(self):
        for consent, key in [(False,'abc'),(True,'')]:
            fake = type('S', (), dict(cloud_ai_consent=consent, gemini_api_key=key))()
            with patch('app.ai_providers.get_settings',return_value=fake):
                with self.assertRaises((PermissionError,RuntimeError)):
                    await GeminiProvider()._post({},purpose='test')

    async def test_status_missing_key_no_network(self):
        fake = type('S', (), dict(gemini_api_key='',cloud_ai_consent=True,gemini_model='gemini-3.8-flash'))()
        with patch('app.ai_providers.get_settings',return_value=fake):
            st=await GeminiProvider().status()
            self.assertFalse(st.configured)

    async def test_status_live_checks_model(self):
        s=type('S',(),dict(gemini_api_key='test-key', cloud_ai_consent=True,gemini_model='gemini-3.8-flash'))()
        class Resp:
            status_code=200
            def json(self): return {'data':[{'id':'gemini-3.8-flash'}]}
        class Client:
            async def __aenter__(self):return self
            async def __aexit__(self,*a):return None
            async def get(self,*a,**kw):return Resp()
        with patch('app.ai_providers.get_settings',return_value=s),patch('app.ai_providers._http_client',return_value=Client()):
            st=await GeminiProvider().status()
            self.assertTrue(st.reachable)

    async def test_admin_only_runtime_switch(self):
        with patch('app.ai_providers.admin_feature_allowed',return_value=False):
            with self.assertRaises(PermissionError):
                await switch_runtime_provider('gemini',actor_user_id=400)

    def test_configuration_upsert_preserves_existing(self):
        text='BOT_TOKEN="secret-bot"\nDEEPSEEK_API_KEY="secret-deepseek"\nAI_PROVIDER="deepseek"\n'
        new=update_env(text,'A'*35,'gemini-3.8-flash')
        self.assertIn('DEEPSEEK_API_KEY="secret-deepseek"',new)
        self.assertIn('AI_PROVIDER="deepseek"',new)
        self.assertIn('GEMINI_API_KEY="'+('A'*35)+'"',new)
        self.assertIn('CLOUD_AI_CONSENT="true"',new)
        again=update_env(new,'A'*35,'gemini-3.8-flash')
        self.assertEqual(new,again)

    def test_configuration_invalid_values(self):
        for key in ('', 'invalid\nINJECT=1', 'short'):
            with self.assertRaises(ValueError): update_env('',key,'gemini-3.8-flash')


if __name__=='__main__': unittest.main()
