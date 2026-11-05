from __future__ import annotations

from dataclasses import dataclass
from typing import Any


# DeepSeek Flash pricing snapshot used only for an approximate comparison; provider billing is authoritative.
# USD per 1,000,000 tokens.
DEEPSEEK_FLASH_RATES = {
    "offpeak": {
        "input_cache_hit": 0.003,
        "input_cache_miss": 0.15,
        "output": 0.60,
    },
    "peak": {
        "input_cache_hit": 0.006,
        "input_cache_miss": 0.30,
        "output": 1.20,
    },
}
PRICING_AS_OF = "2026-10-09"


@dataclass(frozen=True)
class CostEstimate:
    offpeak_usd: float
    peak_usd: float


def estimate_deepseek_flash_cost(
    input_tokens: int,
    output_tokens: int,
    *,
    cache_hit_tokens: int = 0,
    cache_miss_tokens: int | None = None,
) -> CostEstimate:
    """Estimate DeepSeek Flash cost from token counters.

    When local Ollama usage is measured, cache hit/miss accounting is unknown,
    so callers normally leave cache_miss_tokens=None. Then all input tokens are
    priced conservatively as cache misses.
    """
    input_tokens = max(0, int(input_tokens or 0))
    output_tokens = max(0, int(output_tokens or 0))
    cache_hit_tokens = max(0, int(cache_hit_tokens or 0))

    if cache_miss_tokens is None:
        cache_miss_tokens = max(0, input_tokens - cache_hit_tokens)
    else:
        cache_miss_tokens = max(0, int(cache_miss_tokens or 0))

    # Do not price more input than the provider reported.
    if cache_hit_tokens > input_tokens:
        cache_hit_tokens = input_tokens
    if cache_hit_tokens + cache_miss_tokens > input_tokens:
        cache_miss_tokens = max(0, input_tokens - cache_hit_tokens)

    def price(period: str) -> float:
        rates = DEEPSEEK_FLASH_RATES[period]
        return (
            cache_hit_tokens * rates["input_cache_hit"]
            + cache_miss_tokens * rates["input_cache_miss"]
            + output_tokens * rates["output"]
        ) / 1_000_000.0

    return CostEstimate(
        offpeak_usd=price("offpeak"),
        peak_usd=price("peak"),
    )


def format_token_count(value: int) -> str:
    return f"{int(value):,}".replace(",", " ")


def format_usage_report(summary: dict[str, Any], days: int) -> str:
    calls = int(summary.get("calls") or 0)
    input_tokens = int(summary.get("input_tokens") or 0)
    output_tokens = int(summary.get("output_tokens") or 0)
    image_count = int(summary.get("image_count") or 0)
    vision_calls = int(summary.get("vision_calls") or 0)

    cache_hit = int(summary.get("cache_hit_tokens") or 0)
    cache_miss = int(summary.get("cache_miss_tokens") or 0)

    # Current local Ollama calls do not expose DeepSeek cache accounting.
    # If there is no provider cache data, price all input as cache miss.
    have_provider_cache = cache_hit > 0 or cache_miss > 0
    estimate = estimate_deepseek_flash_cost(
        input_tokens,
        output_tokens,
        cache_hit_tokens=cache_hit if have_provider_cache else 0,
        cache_miss_tokens=cache_miss if have_provider_cache else None,
    )

    factor = 30.0 / max(1, days)
    total_tokens = input_tokens + output_tokens

    lines = [
        f"📊 AI usage за {days} дн.",
        "",
        f"Вызовов модели: {calls}",
        f"Вход: {format_token_count(input_tokens)} токенов",
        f"Выход: {format_token_count(output_tokens)} токенов",
        f"Всего: {format_token_count(total_tokens)} токенов",
        f"Vision-вызовов: {vision_calls}",
        f"Изображений/фрагментов: {image_count}",
        "",
        "💵 Эквивалент DeepSeek Flash",
    ]

    if have_provider_cache:
        lines += [
            f"cache hit: {format_token_count(cache_hit)}",
            f"cache miss: {format_token_count(cache_miss)}",
        ]
    else:
        lines.append("локальный input консервативно считаю cache miss")

    lines += [
        f"off-peak: ${estimate.offpeak_usd:.4f}",
        f"peak: ${estimate.peak_usd:.4f}",
        "",
        "📅 Экстраполяция на 30 дней:",
        f"off-peak ≈ ${estimate.offpeak_usd * factor:.2f}/мес",
        f"peak ≈ ${estimate.peak_usd * factor:.2f}/мес",
        "",
        f"Тарифы в калькуляторе: {PRICING_AS_OF}.",
        "⚠️ Оценка локальных Qwen-токенов не равна будущему счёту DeepSeek 1:1; "
        "особенно для изображений. После перехода на API будем считать provider usage напрямую.",
    ]

    providers = summary.get("providers") or []
    if providers:
        lines += ["", "По провайдерам:"]
        for row in providers:
            lines.append(
                f"• {row['provider']} / {row['model']}: {row['calls']} выз.; "
                f"{format_token_count(row['input_tokens'])} in / "
                f"{format_token_count(row['output_tokens'])} out / "
                f"{row['image_count']} img"
            )

    purposes = summary.get("purposes") or []
    if purposes:
        lines += ["", "По типам вызовов:"]
        for row in purposes[:10]:
            lines.append(
                f"• {row['purpose']}: {row['calls']} выз.; "
                f"{format_token_count(row['input_tokens'])} in / "
                f"{format_token_count(row['output_tokens'])} out"
            )

    return "\n".join(lines)
