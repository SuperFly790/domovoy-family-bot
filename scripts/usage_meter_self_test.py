from __future__ import annotations

from app.usage import estimate_deepseek_flash_cost


def main() -> None:
    x = estimate_deepseek_flash_cost(1_000_000, 1_000_000)
    assert abs(x.offpeak_usd - 0.75) < 1e-12
    assert abs(x.peak_usd - 1.50) < 1e-12

    y = estimate_deepseek_flash_cost(
        1_000_000,
        0,
        cache_hit_tokens=900_000,
        cache_miss_tokens=100_000,
    )
    assert abs(y.offpeak_usd - 0.0177) < 1e-12
    assert abs(y.peak_usd - 0.0354) < 1e-12

    print("USAGE_METER_SELF_TEST=PASS")


if __name__ == "__main__":
    main()
