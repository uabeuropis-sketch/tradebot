"""Сторож класса «пыль судят как сделку» (Д-18, 04.12): одно определение paper.is_dust_trade для разбора, ревизии и
эффективности. Закрытие остатка $0 не получает урок «упустили безубыток» и не краснит ревизию."""
from tradebot.crypto import audit, efficiency, paper, postmortem


def _dust_rec():
    return {"id": "12595", "bot": "sch_pairs", "coin": "BNB", "side": "шорт", "pnl": 0.0, "pnl_pct": 0.0, "fees": 0.0,
            "usd_max": 0.0, "hold_h": 3.0,
            "fills": [{"action": "закрыта", "usd": 0.0, "price": 475.7, "result_usd": 0.0, "fee": 0.0}],
            "inside": {"mfe_pct": 0.02, "mae_pct": -0.01, "giveback_pct": 0.02},
            "context": {"atr_pct": 0.01, "regime": 0}}


def test_dust_close_gets_no_false_lesson_anywhere():
    rec = _dust_rec()
    assert paper.is_dust_trade(rec)
    les = postmortem.instant(rec)
    assert les["tags"] == ["пыль"] and "упустили_безубыток" not in les["tags"]
    # старый урок по пыли (записан до починки) ревизию не краснит
    r = audit.check(rec, {"tags": "упустили_безубыток"})
    assert not any("ложный урок" in p for p in r["problems"])
    assert efficiency.is_dust(efficiency.grade(rec))


def test_real_trade_is_never_dust_and_still_judged():
    rec = _dust_rec()
    rec["usd_max"] = 500.0
    rec["fills"] = [{"action": "открыта", "usd": 500.0}, {"action": "закрыта", "usd": 500.0}]
    assert not paper.is_dust_trade(rec)
    assert "пыль" not in postmortem.instant(rec)["tags"]
    assert not paper.is_dust_trade({"id": "x"})          # нет данных о размере — не прячем
