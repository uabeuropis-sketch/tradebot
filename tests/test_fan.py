"""01.12 веер вариантов на живом рынке: на каждый реальный вход — теневые варианты, живая база, уроки."""
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.fan import Fan, VARIANTS, summary, load
from tradebot.crypto.market import Bar

T0 = 1_796_000_000 - 1_796_000_000 % 3600


def _eng(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    e.hist["SOL"] = [Bar(T0 - (20 - i) * 3600, 100, 101, 99, 100) for i in range(20)]   # ATR 2
    e.prices = {"SOL": 100.0}
    e.now = T0
    return e


def test_fan_runs_variants_and_writes_live_row(tmp_path):
    e = _eng(tmp_path)
    f = Fan(tmp_path, "основной", persist=True)
    f.start(e, "trend", "SOL", 1, 100.0)
    assert len(f.open) == 1
    # цена идёт вверх на 10 (5 ATR) за 10 часов, реальной позиции нет — она «закрыта» сразу по цене бара
    for i in range(1, 11):
        e.now = T0 + i * 3600
        px = 100 + i
        f.on_bar(e, "SOL", Bar(e.now - 60, px - 1, px, px - 1.2, px))
    e.now = T0 + 25 * 3600
    f.on_bar(e, "SOL", Bar(e.now - 60, 110, 110, 110, 110))
    rows = load(tmp_path)
    assert len(rows) == 1 and not f.open
    r = rows[0]
    assert float(r["v_skip"]) == 0 and float(r["v_s2t4"]) > 7       # цель 4 ATR = +8%
    assert float(r["v_tight"]) > 2                                   # цель 1,5 ATR = +3%
    assert r["best"] in dict(VARIANTS)
    txt, lessons = summary(rows * 12, e.now, "основной")
    assert "Веер вариантов" in txt and lessons and lessons[0]["bot"] == "trend"


def test_brain_starts_fan_on_real_entry(tmp_path):
    e = _eng(tmp_path)
    assert e.fan is not None
    e.account.fill("trend", "SOL", 1.0, 100.0, False, "тест: вход")
    assert e.account.sleeves["trend"].pos("SOL").qty > 0
    assert any(k.startswith("trend|SOL|") for k in e.fan.open)
