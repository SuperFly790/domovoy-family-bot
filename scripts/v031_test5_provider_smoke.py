from __future__ import annotations

import asyncio
from app.config import get_settings
from app.ai_providers import VALID_PROVIDERS, DeepSeekProvider


def main() -> None:
    s = get_settings()
    assert s.configured_ai_provider in VALID_PROVIDERS
    assert s.deepseek_model == "deepseek-flash" or bool(s.deepseek_model)
    assert s.deepseek_api_key is not None
    assert s.admin_user_id in s.admin_ids
    print("V031_TEST5_PROVIDER_SMOKE=PASS")

if __name__ == "__main__":
    main()
