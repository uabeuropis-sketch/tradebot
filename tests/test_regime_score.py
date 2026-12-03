from tradebot.crypto import regime_score as rs


def test_hit_and_score(tmp_path):
    t0 = 1_800_000_000
    for i in range(14):
        rs.record(tmp_path, t0 + i * 3600, -1, -3, 100.0 - i)        # падение и BTC падает на 1 в час
    rs.record(tmp_path, t0 + 13 * 3600, 1, 2, 50.0)                  # повтор часа не пишется
    r = rs.save(tmp_path, t0 + 14 * 3600)
    assert r["24h"][1] == 8 and r["24h"][0] == 8                      # 6 ч спустя −6% — режим верен
    assert "Точность режима" in rs.text(r)
    assert rs.hit(0, 0.005) and not rs.hit(1, 0.005) and rs.hit(1, 0.02)
