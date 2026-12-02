"""Ожидание на сделку по каждому боту и отсев убыточных (02.12)."""
from datetime import datetime, timezone

from tradebot.crypto import directives, drills, expectancy


def _write(tmp, bot, results, now):
    with (tmp / "trades.csv").open("w") as fh:
        fh.write("id,time_utc,bot,coin,action,side,usd,price,result_usd\n")
        for i, r in enumerate(results):
            t = datetime.fromtimestamp(now - 3600 + i, timezone.utc).isoformat()
            fh.write(f"{i},{t},{bot},X,закрыта,лонг,100,1,{r}\n")


def test_stats_and_cull_asymmetric_bot(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    now = e.now
    _write(tmp_path, "trend", [1.0] * 18 + [-40.0] * 4, now)          # 82% плюсовых, но убыток в 40 раз больше
    st = expectancy.stats(tmp_path, now)
    s = st["trend"]
    assert s["n"] == 22 and round(s["win"], 2) == 0.82 and s["exp"] < 0
    out = expectancy.cull(e, "основной", now, st)
    assert out and "выключен" in out[0]
    _, _, refuse = directives.get(e).apply(now, "trend", "BTC", 1.0, False)
    assert refuse.startswith("директива Центра")
    assert expectancy.cull(e, "основной", now, st) == []                 # повторно не выключает
    assert "ожидание" in expectancy.report(e, "основной", now)


def test_cull_keeps_small_samples_and_profitable(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    now = e.now
    _write(tmp_path, "grid", [-1.0] * 5, now)                            # мало сделок — не судим
    assert expectancy.cull(e, "основной", now) == []
    _write(tmp_path, "grid", [1.0] * 15 + [-2.0] * 6, now)               # ожидание > 0
    assert expectancy.cull(e, "основной", now) == []
