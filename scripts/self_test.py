from __future__ import annotations

import asyncio
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Isolate self-test from the real family database.
tmp = tempfile.TemporaryDirectory(prefix="domovoy_v02_test_")
os.environ.setdefault("BOT_TOKEN", "123456:TEST_TOKEN")
os.environ.setdefault("ADMIN_USER_ID", "1001")
os.environ.setdefault("ALLOWED_USER_IDS", "1001,1002")
os.environ.setdefault("FAMILY_TIMEZONE", "Europe/Moscow")
os.environ["DATABASE_PATH"] = str(Path(tmp.name) / "test.db")
os.environ["ATTACHMENTS_DIR"] = str(Path(tmp.name) / "attachments")
os.environ.setdefault("DEFAULT_PEOPLE", "Тимур,Нина,Семья")

from app.agenda import agenda_for_date, recent_changes  # noqa: E402
from app.categories import seed_categories  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import add_person, cancel_proposal_atomic, connection, create_proposal, get_conversation_state, infer_person_for_activity, init_db, insert_inbox, seed_allowed_users, seed_default_people, set_explicit_context  # noqa: E402
from app.domain import apply_proposal_atomic, build_batch_proposal, build_proposal, resolve_date_expression  # noqa: E402
from app.intent_router import fast_mutation_intent  # noqa: E402
from app.main import _merge_context  # noqa: E402
from app.schedule_parser import parse_school_timetable_text  # noqa: E402
from app.schedule_scope import materialize, monday_for  # noqa: E402
from app.policy import ActionOrigin, GateDecision, gate_batch, gate_intent  # noqa: E402
from app.models import (  # noqa: E402
    BatchExtraction,
    BatchSourceType,
    ExtractedIntent,
    ImportedRecord,
    IntentType,
    ProposalPayload,
)


async def setup() -> None:
    await init_db()
    await seed_allowed_users()
    await seed_default_people()
    for name in ("Тимур", "Нина", "Серёжа", "Оля"):
        await add_person(name)
    await seed_categories()


async def test_atomic_double_confirm() -> None:
    inbox_id, _ = await insert_inbox(1001, 1, 1001, "x", "test", None)
    tomorrow = (datetime.now().date() + timedelta(days=1)).isoformat()
    payload = ProposalPayload(
        intent=ExtractedIntent(intent=IntentType.CREATE_EVENT, person="Тимур", category="BMX", title="Тест", date_expression=tomorrow, start_time="18:00"),
        resolved_date=tomorrow,
        validation_status="NEEDS_CONFIRMATION",
    )
    proposal_id = await create_proposal(1001, inbox_id, "test", materialize(payload.model_dump(mode="json"), "ONCE", actor_id=1001))
    results = await asyncio.gather(
        apply_proposal_atomic(proposal_id, 1001),
        apply_proposal_atomic(proposal_id, 1001),
        return_exceptions=True,
    )
    success = sum(not isinstance(r, Exception) for r in results)
    assert success == 1, f"expected one success, got {results!r}"
    async with connection() as db:
        count = (await (await db.execute("SELECT COUNT(*) c FROM events WHERE title='Тест'")).fetchone())["c"]
        audits = (await (await db.execute("SELECT COUNT(*) c FROM audit_log WHERE source_proposal_id=?", (proposal_id,))).fetchone())["c"]
    assert count == 1 and audits == 1


async def test_recent_changes_timestamp() -> None:
    assert await recent_changes(24), "recent audit entry was not returned"


async def test_school_holiday_moved_override() -> None:
    sample_child_id = await add_person("Тимур")
    today = datetime.now().date()
    source = today + timedelta(days=(1 - today.weekday()) % 7 or 7)
    target = source + timedelta(days=2)
    async with connection() as db:
        cur = await db.execute(
            "INSERT INTO schedule_templates(person_id,category,title,weekday,start_time,timezone,suspend_on_school_holiday) VALUES(?,?,?,?,?,?,1)",
            (sample_child_id, "Школа", "Математика", source.weekday(), "09:00", get_settings().family_timezone),
        )
        tid = cur.lastrowid
        await db.execute("INSERT INTO overrides(template_id,original_date,action,new_date,new_start_time) VALUES(?,?,?,?,?)", (tid, source.isoformat(), "move", target.isoformat(), "10:00"))
        await db.execute("INSERT INTO events(person_id,category,category_key,title,event_date,end_date,timezone) VALUES(?,'Каникулы','school_holiday',?,?,?,?)", (sample_child_id, "Тестовые каникулы", target.isoformat(), target.isoformat(), get_settings().family_timezone))
        await db.commit()
    items = await agenda_for_date(target, "Тимур")
    assert not any(i.title == "Математика" for i in items), items


async def test_batch_school_import() -> None:
    extraction = BatchExtraction(
        document_type="school_timetable",
        inferred_person="Тимур",
        records=[
            ImportedRecord(kind="recurring", category="Школа", title="Математика", weekday=0, sequence_no=1),
            ImportedRecord(kind="recurring", category="Школа", title="Русский язык", weekday=0, sequence_no=2),
            ImportedRecord(kind="recurring", category="Школа", title="Английский", weekday=2, sequence_no=3),
        ],
    )
    batch = await build_batch_proposal(extraction, BatchSourceType.PDF_TEXT)
    assert batch.validation_status == "NEEDS_CONFIRMATION", batch
    inbox_id, _ = await insert_inbox(1001, 2, 1001, "batch", "pdf", None)
    week_start = monday_for(datetime.now().date()).isoformat()
    confirmed = materialize(batch.model_dump(mode="json"), "WEEK", actor_id=1001, start=week_start)
    proposal_id = await create_proposal(1001, inbox_id, "pdf", confirmed)
    await apply_proposal_atomic(proposal_id, 1001)
    async with connection() as db:
        source = f"proposal:{proposal_id}"
        count = (
            await (
                await db.execute(
                    "SELECT COUNT(*) c FROM events WHERE source=?",
                    (source,),
                )
            ).fetchone()
        )["c"]
        seqs = [
            r["sequence_no"]
            for r in await (
                await db.execute(
                    "SELECT sequence_no FROM events WHERE source=? ORDER BY sequence_no",
                    (source,),
                )
            ).fetchall()
        ]
    assert count == 3, count
    assert seqs == [1, 2, 3], seqs


async def test_multiweekday_finite_schedule() -> None:
    end = (datetime.now().date() + timedelta(days=20)).isoformat()
    intent = ExtractedIntent(
        intent=IntentType.CREATE_RECURRING,
        person="Тимур",
        category="BMX",
        title="BMX",
        weekdays=[2, 4],
        start_time="17:00",
        valid_until_expression=end,
    )
    payload = await build_proposal(intent)
    assert payload.validation_status == "NEEDS_CONFIRMATION", payload
    assert payload.resolved_valid_until == end
    inbox_id, _ = await insert_inbox(1001, 3, 1001, "finite", "finite", None)
    start = monday_for(datetime.now().date()).isoformat()
    confirmed = materialize(payload.model_dump(mode="json"), "UNTIL_DATE", actor_id=1001, start=start, end=end)
    proposal_id = await create_proposal(1001, inbox_id, "finite", confirmed)
    await apply_proposal_atomic(proposal_id, 1001)
    async with connection() as db:
        count = (await (await db.execute("SELECT COUNT(*) c FROM schedule_templates WHERE title='BMX' AND start_time='17:00'")).fetchone())["c"]
    assert count >= 2


async def test_activity_person_inference() -> None:
    # BMX was inserted for Тимур in test_multiweekday_finite_schedule.
    assert await infer_person_for_activity("BMX") == "Тимур"


def test_printed_school_parser() -> None:
    sample = """
Сохранено 06.10.2026 в 20:10
Ученик Тимур Тестовый
Расписание на 5 октября — 10 октября
Понедельник, 5 октября
09:30-10:15 Русский язык
10:35-11:20 Математика
Вторник, 6 октября
08:30-09:15 Литературное чтение
09:30-10:15 Иностранный (английский)
язык
Суббота, 10 октября
"""
    parsed = parse_school_timetable_text(sample, instruction="Добавь расписание уроков Тимура", people=["Тимур", "Нина"], now=datetime(2026, 10, 6).date())
    assert parsed is not None
    assert parsed.inferred_person == "Тимур"
    assert len(parsed.records) == 4, parsed.records
    assert all(r.kind == "event" for r in parsed.records)
    assert all(r.category == "Школа" for r in parsed.records)
    assert parsed.records[0].date_expression == "2026-10-05"
    assert parsed.records[0].start_time == "09:30"
    assert parsed.records[-1].title == "Иностранный (английский) язык"


def test_natural_all_week_bmx() -> None:
    # Implicit query history must NOT be reused for mutations.
    implicit = fast_mutation_intent(
        "Тренировки BMX всю неделю в 17", ["Тимур", "Нина"], {"last_person": "Нина"}
    )
    assert implicit is not None
    assert implicit.person is None

    # Explicit user-controlled context may be reused safely.
    intent = fast_mutation_intent(
        "Тренировки BMX всю неделю в 17",
        ["Тимур", "Нина"],
        {"last_person": "Нина", "explicit_context": {"person": "Тимур"}},
    )
    assert intent is not None
    assert intent.intent == IntentType.CREATE_RECURRING
    assert intent.person == "Тимур"
    assert intent.weekdays == [0, 1, 2, 3, 4, 5, 6]
    assert intent.start_time == "17:00"
    assert intent.valid_until_expression == "до конца недели"


def test_next_week_weekdays() -> None:
    intent = fast_mutation_intent(
        "BMX на следующей неделе по будням в 17",
        ["Тимур", "Нина"],
        {"explicit_context": {"person": "Тимур"}},
    )
    assert intent is not None
    assert intent.person == "Тимур"
    assert intent.weekdays == [0, 1, 2, 3, 4]
    assert intent.date_expression == "следующий понедельник"
    assert intent.valid_until_expression == "следующее воскресенье"


def test_next_weekday_resolution() -> None:
    reference = datetime(2026, 10, 6, 12, 0)  # Tuesday
    assert resolve_date_expression("следующий понедельник", reference) == "2026-10-12"
    assert resolve_date_expression("следующее воскресенье", reference) == "2026-10-11"


async def test_mutation_context_merge_safety() -> None:
    base = ExtractedIntent(
        intent=IntentType.CREATE_RECURRING,
        category="BMX",
        title="BMX",
        weekdays=[0],
        start_time="17:00",
    )
    implicit = await _merge_context(base, {"last_person": "Нина", "explicit_context": {}})
    assert implicit.person is None

    explicit = await _merge_context(base, {"last_person": "Нина", "explicit_context": {"person": "Тимур"}})
    assert explicit.person == "Тимур"


async def test_explicit_context_storage() -> None:
    await set_explicit_context(1001, 1001, person="Тимур", source_mode="school_timetable", category="Школа")
    state = await get_conversation_state(1001, 1001)
    assert state is not None
    ctx = state.get("explicit_context") or {}
    assert ctx.get("person") == "Тимур"
    assert ctx.get("source_mode") == "school_timetable"
    assert ctx.get("category") == "Школа"


async def test_cancel_confirm_race() -> None:
    inbox_id, _ = await insert_inbox(1001, 50, 1001, "race", "race", None)
    target = (datetime.now().date() + timedelta(days=4)).isoformat()
    payload = await build_proposal(
        ExtractedIntent(
            intent=IntentType.CREATE_EVENT,
            person="Тимур",
            category="BMX",
            title="RaceGuard",
            date_expression=target,
            start_time="19:00",
        )
    )
    proposal_id = await create_proposal(1001, inbox_id, "race", materialize(payload.model_dump(mode="json"), "ONCE", actor_id=1001))
    results = await asyncio.gather(
        apply_proposal_atomic(proposal_id, 1001),
        cancel_proposal_atomic(proposal_id, 1001),
        return_exceptions=True,
    )
    winners = 0
    if not isinstance(results[0], Exception):
        winners += 1
    if results[1] is True:
        winners += 1
    assert winners == 1, results
    async with connection() as db:
        count = (await (await db.execute("SELECT COUNT(*) c FROM events WHERE title='RaceGuard'")).fetchone())["c"]
    assert count in {0, 1}


async def test_batch_revalidation_guard() -> None:
    inbox_id, _ = await insert_inbox(1001, 51, 1001, "revalidate", "revalidate", None)
    target = (datetime.now().date() + timedelta(days=5)).isoformat()
    unsafe_snapshot = ProposalPayload(
        intent=ExtractedIntent(
            intent=IntentType.CREATE_EVENT,
            person="Несуществующий",
            category="BMX",
            title="MustNotWrite",
            date_expression=target,
            start_time="18:00",
        ),
        resolved_date=target,
        validation_status="NEEDS_CONFIRMATION",
    )
    proposal_id = await create_proposal(1001, inbox_id, "revalidate", materialize(unsafe_snapshot.model_dump(mode="json"), "ONCE", actor_id=1001))
    failed = False
    try:
        await apply_proposal_atomic(proposal_id, 1001)
    except ValueError:
        failed = True
    assert failed
    async with connection() as db:
        count = (await (await db.execute("SELECT COUNT(*) c FROM events WHERE title='MustNotWrite'")).fetchone())["c"]
        status = (await (await db.execute("SELECT status FROM proposals WHERE id=?", (proposal_id,))).fetchone())["status"]
    assert count == 0
    assert status == "pending"


def test_time_normalization() -> None:
    a = ExtractedIntent(intent=IntentType.CREATE_EVENT, start_time="2026-10-05T09:30:00+03:00")
    b = ImportedRecord(title="x", start_time="17")
    assert a.start_time == "09:30"
    assert b.start_time == "17:00"


def test_policy_gate() -> None:
    q = ExtractedIntent(intent=IntentType.QUERY_AGENDA, person="Тимур", date_expression="завтра")
    m = ExtractedIntent(intent=IntentType.CREATE_EVENT, person="Тимур", title="BMX", date_expression="завтра", start_time="17:00")
    assert gate_intent(q).decision == GateDecision.ALLOW
    assert gate_intent(m).decision == GateDecision.ASK


def test_import_provenance_model() -> None:
    rec = ImportedRecord(title="Математика", confidence=0.61, provenance="vision_transcription", source_evidence="09:30 Математика")
    assert rec.confidence == 0.61
    assert rec.provenance == "vision_transcription"


async def test_batch_gate_never_auto_allows() -> None:
    extraction = BatchExtraction(
        document_type="generic",
        records=[ImportedRecord(kind="event", person="Тимур", title="Тест", date_expression=(datetime.now().date()+timedelta(days=1)).isoformat(), confidence=0.9)],
    )
    batch = await build_batch_proposal(extraction, BatchSourceType.TEXT)
    assert gate_batch(batch, origin=ActionOrigin.DOCUMENT).decision == GateDecision.ASK


async def main() -> None:
    await setup()
    await test_atomic_double_confirm()
    await test_recent_changes_timestamp()
    await test_school_holiday_moved_override()
    await test_batch_school_import()
    await test_multiweekday_finite_schedule()
    await test_activity_person_inference()
    await test_mutation_context_merge_safety()
    await test_explicit_context_storage()
    await test_cancel_confirm_race()
    await test_batch_revalidation_guard()
    test_printed_school_parser()
    test_natural_all_week_bmx()
    test_next_week_weekdays()
    test_next_weekday_resolution()
    test_time_normalization()
    test_policy_gate()
    test_import_provenance_model()
    await test_batch_gate_never_auto_allows()
    print("SELF_TEST_OVERALL=PASS")


if __name__ == "__main__":
    asyncio.run(main())
