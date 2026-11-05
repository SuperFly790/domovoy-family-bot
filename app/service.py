"""Only supported production entrypoint; singleton spans every release."""
import asyncio
import os
from pathlib import Path
from deploy.common import Lock


def main():
    root = Path(os.environ['DOMOVOY_ROOT'])
    from .runtime import configure_logging
    configure_logging()
    from deploy.token_lock import token_lock
    from .config import get_settings
    with Lock(root/'locks/bot.lock'), token_lock(get_settings().bot_token):
        from .main import main as run
        try:
            asyncio.run(run())
        except Exception:
            import logging
            logging.getLogger('domovoy').exception('Fatal application failure')
            raise
        finally:
            (root/'shared/state/ready.json').unlink(missing_ok=True)


if __name__ == '__main__':
    main()
