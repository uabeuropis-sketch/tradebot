import pytest


@pytest.fixture(autouse=True)
def _no_partner_jokes(monkeypatch):
    """Шутки для партнёра проверяются отдельным тестом, в остальных ответы сравниваются точно."""
    import tradebot.crypto.panel as panel
    monkeypatch.setattr(panel, "PARTNER_JOKES", False)
    monkeypatch.setattr(panel, "QUESTION_TAGS", False)
