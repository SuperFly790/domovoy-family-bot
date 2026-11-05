import unittest
from tests import test_runtime as _runtime
from datetime import date,timedelta
from pathlib import Path
import os
import time


class ImportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await _runtime.RuntimeTests.asyncSetUp(self)
        from app.db import add_person
        for name in ('Тимур','Нина'):
            await add_person(name,kind='child')
    async def test_scan_and_image_pipeline(self):
        from PIL import Image
        from pypdf import PdfWriter
        from app.media import load_document
        p=Path(self.tmp.name)/'image.png';Image.new('RGB',(200,100),'white').save(p)
        image=load_document(p);self.assertEqual(image.source_type,'image_document');self.assertTrue(image.images)
        pdf=Path(self.tmp.name)/'scan.pdf'
        w=PdfWriter();w.add_blank_page(width=100,height=100)
        with pdf.open('wb') as f:w.write(f)
        scan=load_document(pdf);self.assertEqual(scan.source_type,'pdf_scan');self.assertTrue(scan.images)
    async def test_text_pdf_pipeline(self):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject
        from app.media import load_document
        w=PdfWriter();page=w.add_blank_page(width=500,height=500)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):w._add_object(font)})})
        stream=DecodedStreamObject();stream.set_data(b'BT /F1 10 Tf 10 450 Td ('+b'Monday 09:00 Mathematics. '*10+b') Tj ET')
        page[NameObject('/Contents')]=w._add_object(stream)
        p=Path(self.tmp.name)/'text.pdf'
        with p.open('wb') as f:w.write(f)
        result=load_document(p);self.assertEqual(result.source_type,'pdf_text');self.assertEqual(result.images,[])
    async def test_cleanup_protects_active_wizard(self):
        from app.config import get_settings
        from app.db import create_wizard_session
        from app.media import cleanup_old_attachments
        root=Path(get_settings().attachments_dir);protected=root/'live.png';orphan=root/'old.png'
        for p in (protected,orphan):p.write_bytes(b'test');os.utime(p,(time.time()-20*86400,)*2)
        await create_wizard_session(kind='import',chat_id=1001,user_id=1001,file_path=str(protected))
        self.assertEqual(await cleanup_old_attachments(),1);self.assertTrue(protected.exists());self.assertFalse(orphan.exists())
    async def proposal(self, records, message_id, sha=None, replace=False):
        from app.models import BatchExtraction,BatchSourceType
        from app.domain import build_batch_proposal
        from app.db import insert_inbox,create_proposal,create_wizard_session,update_wizard_session
        payload=await build_batch_proposal(BatchExtraction(document_type='generic',records=records),BatchSourceType.PDF_TEXT)
        if replace:payload.import_mode='replace'
        inbox,_=await insert_inbox(1001,message_id,1001,str(message_id),'fixture',None)
        from app.schedule_scope import materialize
        scoped = materialize(payload.model_dump(mode='json'), 'ONCE', actor_id=1001)
        pid=await create_proposal(1001,inbox,'fixture',scoped)
        if sha:
            wiz=await create_wizard_session(kind='import',chat_id=1001,user_id=1001,inbox_id=inbox,file_sha256=sha)
            await update_wizard_session(wiz,chat_id=1001,user_id=1001,proposal_id=pid)
        return pid
    async def test_duplicate_file_sha_is_atomic(self):
        from app.models import ImportedRecord
        from app.domain import apply_proposal_atomic
        from app.db import connection
        r=[ImportedRecord(kind='event',person='Тимур',category='BMX',title='BMX',date_expression=(date.today()+timedelta(days=2)).isoformat(),start_time='17:00')]
        first=await self.proposal(r,1,'a'*64);await apply_proposal_atomic(first,1001)
        second=await self.proposal(r,2,'a'*64)
        with self.assertRaises(ValueError):await apply_proposal_atomic(second,1001)
        async with connection() as db:self.assertEqual((await (await db.execute('SELECT COUNT(*) FROM events')).fetchone())[0],1)
    async def test_mixed_category_replace_rejected_without_write(self):
        from app.models import ImportedRecord
        from app.domain import apply_proposal_atomic
        from app.db import connection
        target=(date.today()+timedelta(days=2)).isoformat()
        records=[ImportedRecord(kind='event',person='Тимур',category=c,title=c,date_expression=target,start_time='17:00') for c in ('BMX','Школа')]
        pid=await self.proposal(records,3,replace=True)
        with self.assertRaises(ValueError):await apply_proposal_atomic(pid,1001)
        async with connection() as db:self.assertEqual((await (await db.execute('SELECT COUNT(*) FROM events')).fetchone())[0],0)
    async def test_pair_holidays_preserve_extracurricular(self):
        from app.models import ImportedRecord
        from app.domain import apply_proposal_atomic
        from app.db import connection
        from app.agenda import agenda_for_date
        target=date.today()+timedelta(days=2)
        records=[ImportedRecord(kind='event',person=p,category='Каникулы',title='Каникулы',date_expression=target.isoformat(),end_date_expression=(target+timedelta(days=7)).isoformat()) for p in ('Тимур','Нина')]
        pid=await self.proposal(records,4);await apply_proposal_atomic(pid,1001)
        async with connection() as db:
            people=await (await db.execute("SELECT id FROM people WHERE name IN ('Тимур','Нина')")).fetchall()
            for person in people:
                for title,key in (('Математика','school'),('BMX','bmx')):
                    await db.execute('INSERT INTO events(person_id,category,category_key,title,event_date,timezone) VALUES(?,?,?,?,?,?)',(person[0],title,key,title,target.isoformat(),'Europe/Moscow'))
            await db.commit()
        for person in ('Тимур','Нина'):
            agenda=await agenda_for_date(target,person)
            self.assertFalse(any(i.title=='Математика' for i in agenda));self.assertTrue(any(i.title=='BMX' for i in agenda))
