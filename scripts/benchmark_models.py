from __future__ import annotations

import json
import sys
import time

import httpx
from pydantic import BaseModel


class Result(BaseModel):
    intent: str
    person: str | None = None
    date_expression: str | None = None
    start_time: str | None = None


TESTS = [
    ("Что завтра у Тимура?", {"intent": "query_agenda", "person": "Тимур"}),
    ("А у Нины?", {"intent": "query_agenda", "person": "Нина"}),
    ("У Тимура завтра BMX перенесли на 19:00", {"intent": "reschedule_event", "person": "Тимур", "start_time": "19:00"}),
    ("Когда каникулы?", {"intent": "query_holidays"}),
    ("Что изменилось за сутки?", {"intent": "query_changes"}),
    ("Объясни ребёнку, почему небо синее", {"intent": "general_question"}),
]


def run(model: str) -> tuple[int, float]:
    schema = Result.model_json_schema()
    ok = 0
    total_time = 0.0
    with httpx.Client(timeout=60.0) as client:
        for text, expected in TESTS:
            body = {
                "model": model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Ты маршрутизатор семейного бота. Intent только: query_agenda, query_holidays, "
                            "query_changes, reschedule_event, general_question. Люди: Тимур, Нина. "
                            "Не вычисляй дату. Верни JSON по схеме. Контекст для фразы 'А у Нины?': предыдущий вопрос был 'Что завтра у Тимура?'."
                        ),
                    },
                    {"role": "user", "content": text},
                ],
                "format": schema,
                "think": False,
                "stream": False,
                "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 180},
            }
            t0 = time.perf_counter()
            response = client.post("http://127.0.0.1:11434/api/chat", json=body)
            response.raise_for_status()
            total_time += time.perf_counter() - t0
            try:
                parsed = Result.model_validate_json(response.json()["message"]["content"])
                data = parsed.model_dump()
                passed = all(data.get(k) == v for k, v in expected.items())
            except Exception:
                passed = False
                data = {"raw": response.text[:200]}
            ok += int(passed)
            print(json.dumps({"model": model, "prompt": text, "pass": passed, "result": data}, ensure_ascii=False))
    return ok, total_time


def main() -> int:
    models = sys.argv[1:] or ["qwen3.5:4b-q8_0", "qwen3.5:9b-q8_0"]
    summary = []
    for model in models:
        ok, elapsed = run(model)
        summary.append((model, ok, elapsed))
    print("\n=== SUMMARY ===")
    for model, ok, elapsed in summary:
        print(f"{model}: {ok}/{len(TESTS)} correct; total={elapsed:.2f}s; avg={elapsed/len(TESTS):.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
