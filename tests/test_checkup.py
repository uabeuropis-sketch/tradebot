

def test_dust_entries_before_guard_are_inherited_but_any_later_is_red(tmp_path):
    """Д-6: пыль $0,00 до починки #464 — унаследованная, не красная; пыль после неё и любой настоящий вход без
    решения мозга — красные (сторож класса «вход мимо мозга»)."""
    import time
    from datetime import datetime, timezone
    from tradebot.crypto.checkup import check_brain_saw_entries
    now = datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc).timestamp()
    head = "id,time_utc,bot,coin,action,side,usd,price,avg_entry,result_usd,fee,reason,brain\n"
    legacy = "10811,2026-12-04T17:00:00+00:00,sch_pairs,INJ,открыта,лонг,0.00,6.1,6.1,0,0,пары,\n"
    ok = "10900,2026-12-04T18:00:00+00:00,cta,SOL,открыта,шорт,120.00,1,1,0,0,x,№500\n"
    (tmp_path / "trades.csv").write_text(head + legacy + ok)
    r = check_brain_saw_entries(tmp_path, now, "основной")
    assert r["ok"] and "унаследовано" in r["detail"]
    later_dust = "10950,2026-12-04T19:00:00+00:00,sch_pairs,BTC,открыта,шорт,0.00,1,1,0,0,пары,\n"
    (tmp_path / "trades.csv").write_text(head + legacy + ok + later_dust)
    assert not check_brain_saw_entries(tmp_path, now, "основной")["ok"]
    real = "10960,2026-12-04T17:10:00+00:00,cta,ETH,открыта,шорт,300.00,1,1,0,0,x,\n"
    (tmp_path / "trades.csv").write_text(head + legacy + real)
    assert not check_brain_saw_entries(tmp_path, now, "основной")["ok"]
