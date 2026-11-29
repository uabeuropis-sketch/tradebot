"""Отчёт-карточка: цифры, кривая счёта, боты — картинкой; без matplotlib/выключено — текстом."""
from tradebot.crypto import cards
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine


def _eng(tmp_path):
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=True)
    e.now = 1_795_990_000
    e.equity_log = [(e.now - (40 - i) * 3600, 10_000 - i * 5) for i in range(40)]
    e.bot_daily = [(e.now // 86400 - 1, {b: s.capital for b, s in e.account.sleeves.items()})]
    e.day_start_equity = 10_100
    return e


def test_card_snapshot_and_render(tmp_path):
    e = _eng(tmp_path)
    next(iter(e.account.sleeves.values())).realized = 50
    d = cards.snapshot(e, "📊 Дневной отчёт")
    assert d["change"] is not None and len(d["bots"]) == len(e.account.sleeves) and len(d["curve"]) >= 2
    assert max(b["change"] for b in d["bots"]) == 50
    png = cards.render(d)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 20000
    assert "Дневной отчёт" in cards.caption(d) and "просадка" in cards.caption(d)


def test_daily_report_goes_as_card_then_text(tmp_path, monkeypatch):
    e = _eng(tmp_path)
    e._card_or_text("📊 Дневной отчёт", "day", "подробный текст")
    assert len(e.cards) == 1 and e.cards[0]["text"] == "подробный текст" and not e.events
    monkeypatch.setattr(cards, "CARDS", False)
    e._card_or_text("📊 Дневной отчёт", "day", "текст2")
    assert e.events == ["текст2"]


def test_tip_is_plain_words():
    base = {"period": "day", "paused": "", "dd": -0.02}
    assert "Спокойные" in cards._tip({**base, "change": 0.001})
    assert "Тяжёлые" in cards._tip({**base, "change": -0.03})
    assert "тормоз" in cards._tip({**base, "change": -0.03, "dd": -0.12})


def test_progress_card_renders(tmp_path):
    from tradebot.crypto import progress
    png = progress.card(tmp_path, 1_795_990_000)
    assert png and png[:8] == b"\x89PNG\r\n\x1a\n"
    secs = [("Арена", "✅", "сделано", "дальше"), ("Карта режим → боты", "❌", "x " * 80, "y " * 80)]
    assert cards.progress_render("29.11.2026", secs, ["выпуск"])[:4] == b"\x89PNG"
    assert "→" in cards._plain("режим → боты") and "📐" not in cards._plain("📐 отчёт")
