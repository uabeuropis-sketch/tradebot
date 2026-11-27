"""Start the Telegram control panel:  python scripts/run_telegram.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tradebot.telegram_bot import TelegramPanel  # noqa: E402

if __name__ == "__main__":
    TelegramPanel().run_forever()
