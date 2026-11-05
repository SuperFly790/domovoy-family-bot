from pathlib import Path

def main():
    src = Path("app/main.py").read_text(encoding="utf-8")
    required = [
        "auto_recognition",
        "РЕЖИМ: АВТОМАТИЧЕСКОЕ РАСПОЗНАВАНИЕ",
        "Распознаю документ целиком",
        "conversation_state=state if auto_mode else {}",
        "infer_person_for_activity",
        "fast_single_event_intent",
        "Просто написать",
    ]
    for x in required:
        assert x in src, x
    print("V031_TEST42_AUTO_IMPORT_SMOKE=PASS")

if __name__ == "__main__":
    main()
