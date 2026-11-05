"""Static smoke test for the school-holiday import wizard and category keyboard."""
import ast
from pathlib import Path


def _import_keyboard_categories(src: str) -> list[str]:
    tree = ast.parse(src, filename="app/main.py")
    functions = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "import_category_keyboard"
    ]
    assert len(functions) == 1, "import_category_keyboard missing or duplicated"
    values = [
        node.value for node in functions[0].body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "keys" for t in node.targets)
    ]
    assert len(values) == 1, "import_category_keyboard keys assignment missing or duplicated"
    keys = ast.literal_eval(values[0])
    assert isinstance(keys, list) and all(isinstance(k, str) for k in keys), "invalid category keys"
    assert len(keys) == len(set(keys)), "duplicate import category key"
    return keys


def main() -> None:
    src = Path("app/main.py").read_text(encoding="utf-8")
    checks = [
        "holiday_menu_keyboard",
        "holiday_photo_wait",
        "holiday_import_person_keyboard",
        'callback_data="holiday:photo"',
        'callback_data=f"imp:{session_id}:hp:both"',
        "ЭТО СПЕЦИАЛЬНЫЙ ИМПОРТ ШКОЛЬНЫХ КАНИКУЛ",
        "Это именно периоды каникул",
    ]
    for value in checks:
        assert value in src, value
    keys = _import_keyboard_categories(src)
    for expected in ("school_holiday", "bmx"):
        assert expected in keys, f"import_category_keyboard missing {expected}"
    print("V031_TEST41_HOLIDAY_IMPORT_SMOKE=PASS")


if __name__ == "__main__":
    main()
