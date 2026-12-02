import time

from tradebot.crypto.panel import export_trades_csv


def test_export_trades_csv_filters_days(tmp_path):
    """02.12 В-14: /export — сделки за N дней одним CSV с обоснованием и решением мозга."""
    now = time.time()
    old = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 10 * 86400))
    new = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 3600))
    (tmp_path / "trades.csv").write_text(
        "id,time_utc,bot,coin,action,side,usd,price,avg_entry,result_usd,fee,reason,brain\n"
        f"1,{old},grid,ETH,открыта,лонг,100,1,1,0,0.1,старая,одобрено\n"
        f'2,{new},grid,ETH,открыта,лонг,100,1,1,0,0.1,"сетка: шаг −2%, лот 1",одобрено: в пределах лимитов\n')
    name, data = export_trades_csv(tmp_path, 5, now)
    txt = data.decode("utf-8-sig")
    assert name.endswith(".csv") and "сетка: шаг" in txt and "старая" not in txt
    assert export_trades_csv(tmp_path, 5, now + 30 * 86400) == ("", b"")
