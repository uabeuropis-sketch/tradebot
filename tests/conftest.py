import os

# Тесты не должны зависеть от настроек сервера из config/settings.env (их проверяет test_repo_settings.py)
os.environ["REPO_SETTINGS"] = "off"

import pytest


@pytest.fixture(autouse=True)
def _no_partner_jokes(monkeypatch):
    """Шутки для партнёра проверяются отдельным тестом, в остальных ответы сравниваются точно."""
    import tradebot.crypto.panel as panel
    monkeypatch.setattr(panel, "PARTNER_JOKES", False)
    monkeypatch.setattr(panel, "QUESTION_TAGS", False)
