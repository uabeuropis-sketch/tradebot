import os

# Тесты не должны зависеть от настроек сервера из config/settings.env (их проверяет test_repo_settings.py)
os.environ["REPO_SETTINGS"] = "off"

# Тесты не должны видеть Id чатов и ключи сервера (из окружения или .env через load_dotenv):
# пустая строка, а не удаление, — load_dotenv не перезаписывает уже заданные переменные.
for _k in ("TELEGRAM_ALLOWED_CHAT_ID", "TELEGRAM_PARTNER_CHAT_IDS", "TELEGRAM_VIEWER_CHAT_IDS",
           "TELEGRAM_GROUP_CHAT_ID", "TELEGRAM_BOT_TOKEN", "CRYPTO_TELEGRAM_BOT_TOKEN",
           "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
    os.environ[_k] = ""

import pytest


@pytest.fixture(autouse=True)
def _no_partner_jokes(monkeypatch):
    """Шутки для партнёра проверяются отдельным тестом, в остальных ответы сравниваются точно."""
    import tradebot.crypto.panel as panel
    monkeypatch.setattr(panel, "PARTNER_JOKES", False)
    monkeypatch.setattr(panel, "QUESTION_TAGS", False)
