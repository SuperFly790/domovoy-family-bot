from __future__ import annotations
import re


def parse_time(raw: str):
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?:\s*[-–—]\s*(\d{1,2}):(\d{2}))?\s*", raw)
    if not m:
        return None
    sh, sm = int(m.group(1)), int(m.group(2))
    eh = int(m.group(3)) if m.group(3) is not None else None
    em = int(m.group(4)) if m.group(4) is not None else None
    if sh > 23 or sm > 59 or (eh is not None and (eh > 23 or em is None or em > 59)):
        return None
    return f"{sh:02d}:{sm:02d}", (f"{eh:02d}:{em:02d}" if eh is not None else None)


def main():
    assert parse_time("17:00") == ("17:00", None)
    assert parse_time("8:30-9:15") == ("08:30", "09:15")
    assert parse_time("24:00") is None
    assert parse_time("18:99") is None
    print("MANUAL_EDITOR_SMOKE=PASS")


if __name__ == "__main__":
    main()
