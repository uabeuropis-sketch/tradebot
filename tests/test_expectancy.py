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


def test_double_close_after_sigkill_counted_once(tmp_path):
    from datetime import datetime, timezone
    from tradebot.crypto import expectancy
    now = 1_800_000_000
    t = datetime.fromtimestamp(now - 600, timezone.utc).isoformat()
    rows = ["id,time_utc,bot,coin,action,side,usd,price,avg_entry,result_usd,fee,reason,brain",
            f"А-1,{t},trend,ETH,закрыта,лонг,100,1,1,-40,0,стоп,",
            f"А-9,{t},trend,ETH,закрыта,лонг,100,1,1,-40,0,стоп,",      # тот же выход второй раз после SIGKILL
            f"А-2,{t},trend,ETH,закрыта,лонг,100,1,1.2,10,0,цель,"]
    (tmp_path / "trades.csv").write_text("\n".join(rows) + "\n")
    s = expectancy.stats(tmp_path, now)["trend"]
    assert s["n"] == 2 and s["total"] == -30


def test_directives_exported_for_center_check():
    from tradebot.crypto import export
    assert "directives.json" in export.EXPORT_FILES


def test_cull_per_side_keeps_side_with_little_history(tmp_path):
    """03.12 Ц-47: сетка теряла на лонгах (34 × −1,13$), шортов было 13 × −0,16$ — запрещать шорты нельзя."""
    e = drills._engine(tmp_path, persist=True)
    now = e.now
    with (tmp_path / "trades.csv").open("w") as fh:
        fh.write("id,time_utc,bot,coin,action,side,usd,price,result_usd\n")
        for i in range(34):
            t = datetime.fromtimestamp(now - 3600 + i, timezone.utc).isoformat()
            fh.write(f"{i},{t},grid,X,закрыта,лонг,100,1,-1.13\n")
        for i in range(13):
            t = datetime.fromtimestamp(now - 1800 + i, timezone.utc).isoformat()
            fh.write(f"{100 + i},{t},grid,X,закрыта,шорт,100,1,-0.16\n")
    out = expectancy.cull(e, "основной", now)
    assert len(out) == 1 and "лонг" in out[0]
    kinds = {d["kind"] for d in directives.get(e).active(now, "grid") if d["bot"] == "grid"}
    assert kinds == {"no_long"}
    assert expectancy.stats(tmp_path, now)["grid"]["n"] == 47        # общий отчёт — по боту, как раньше


def test_reset_cuts_window_and_lifts_pre_reset_cull(tmp_path):
    """04.12 Ц-68: после сброса счёта отсев не судит новый счёт сделками старого; запрет по старым — снимается."""
    import json
    e = drills._engine(tmp_path, persist=True)
    now = e.now
    _write(tmp_path, "grid", [-1.0] * 25, now)                           # 25 убыточных за час до now
    out = expectancy.cull(e, "основной", now - 1)                        # до сброса — запрет законный
    assert out and directives.get(e).active(now, "grid")
    (tmp_path / "reset_x.json").write_text(json.dumps({"phase": "done", "t_begin": now - 10}))
    assert expectancy.stats(tmp_path, now) == {}                         # все сделки — до сброса
    out = expectancy.cull(e, "основной", now)
    assert out and out[0].startswith("↩️") and not directives.get(e).active(now, "grid")
    # новый счёт сам набрал минус — запрет возвращается и больше не снимается
    _write(tmp_path, "grid", [-1.0] * 3630, now + 3600)                 # 30 сделок уже после сброса
    st = expectancy.stats(tmp_path, now + 3700, by_side=True)
    assert st[("grid", "лонг")]["n"] >= 20
    out = expectancy.cull(e, "основной", now + 3700, st)
    assert out and "выключен" in out[-1]
    assert expectancy.cull(e, "основной", now + 3700, st) == []


def test_reset_marker_fresh_is_ignored(tmp_path):
    import json
    (tmp_path / "reset_y.json").write_text(json.dumps({"phase": "fresh", "t_begin": 5}))
    assert expectancy.reset_ts(tmp_path) == 0
