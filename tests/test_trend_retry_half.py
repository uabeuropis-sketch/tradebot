"""05.12: TREND_RETRY_1H=half — повторный часовой вход тренда половинным размером."""
from tradebot.crypto import strategies as S


def test_retry_half_from_env(monkeypatch):
    class B:
        pass
    monkeypatch.setenv("TREND_RETRY_1H", "half")
    b = S.TrendBot.speed_from_env(B())
    assert b.retry_1h is True and b.retry_k == 0.5
    monkeypatch.setenv("TREND_RETRY_1H", "on")
    b = S.TrendBot.speed_from_env(B())
    assert b.retry_1h is True and b.retry_k == 1.0
    monkeypatch.setenv("TREND_RETRY_1H", "off")
    b = S.TrendBot.speed_from_env(B())
    assert b.retry_1h is False
