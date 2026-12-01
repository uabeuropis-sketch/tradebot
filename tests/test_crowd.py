from tradebot.crypto import crowd


def test_crowd_verdict_halves_and_blocks():
    crowd._snap.clear(); crowd._oi_hist.clear()
    t0 = 1_000_000.0
    crowd.update({"SOL": {"funding_ann": 0.05, "oi_usd": 100.0}, "ETH": {"funding_ann": 0.45, "oi_usd": 100.0}}, t0)
    assert crowd.verdict("SOL", 1, t0)[0] == 1.0                  # обычный фандинг — без изменений
    m, why = crowd.verdict("ETH", 1, t0)
    assert m == 0.5 and "вдвое" in why                             # толпа в лонгах — размер вдвое
    assert crowd.verdict("ETH", -1, t0)[0] == 1.0                 # шорт против толпы не трогаем
    crowd.update({"ETH": {"funding_ann": 0.45, "oi_usd": 115.0}}, t0 + 22 * 3600)
    m, why = crowd.verdict("ETH", 1, t0 + 22 * 3600)
    assert m == 0.0 and "открытый интерес" in why                  # и ещё набегают — не входим
    crowd.update({"BTC": {"funding_ann": -0.2, "oi_usd": 1.0}}, t0 + 23 * 3600)
    assert crowd.verdict("BTC", -1, t0 + 23 * 3600)[0] == 0.5      # зеркально для шорта
    assert crowd.verdict("XRP", 1, t0)[0] == 1.0                   # нет данных — фильтр молчит
