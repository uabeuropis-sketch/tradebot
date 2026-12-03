from types import SimpleNamespace

from tradebot.crypto import benchmarks as bm
from tradebot.crypto.paper import Position


def _row(addr, acct, mroi, apnl, vlm):
    return {"ethAddress": addr, "accountValue": str(acct), "displayName": None,
            "windowPerformances": [["month", {"pnl": "1", "roi": str(mroi), "vlm": str(vlm)}],
                                   ["allTime", {"pnl": str(apnl), "roi": "1", "vlm": "1"}]]}


BOARD = {"leaderboardRows": [_row("good", 500_000, 0.2, 1e6, 5e6), _row("small", 5_000, 0.9, 1e5, 1e6),
                             _row("loser", 500_000, 0.3, -1e5, 5e6), _row("lucky", 900_000, 0.8, 1e6, 9e6),
                             _row("young", 300_000, 0.1, 1e5, 1e6)]}
DAY_MS = 86400_000


def _post(body):
    u = body["user"]
    if body["type"] == "portfolio":
        if u == "lucky":        # просадка 60%
            h = [[0, "100"], [100 * DAY_MS, "40"], [120 * DAY_MS, "200"]]
        elif u == "young":      # 30 дней истории
            h = [[0, "100"], [30 * DAY_MS, "120"]]
        else:
            h = [[0, "100"], [60 * DAY_MS, "90"], [200 * DAY_MS, "150"]]
        return [["allTime", {"accountValueHistory": h}]]
    side = "-1.0" if u == "good" else "1.0"
    return {"marginSummary": {"accountValue": "100", "totalNtlPos": "200"},
            "assetPositions": [{"position": {"coin": "ETH", "szi": side, "positionValue": "1000", "entryPx": "1"}}]}


def test_prefilter_drops_small_and_losers():
    names = [c["addr"] for c in bm.prefilter(BOARD)]
    assert "small" not in names and "loser" not in names and "good" in names


def test_select_drops_lucky_and_young(monkeypatch):
    monkeypatch.setattr(bm.time, "sleep", lambda s: None)
    sel = bm.select(bm.prefilter(BOARD), _post)
    assert [s["addr"] for s in sel] == ["good"]
    assert sel[0]["dd"] == -0.1 and sel[0]["days"] == 200


def test_compare_flags_majority_against():
    books = {"a": [{"coin": "ETH", "side": -1}], "b": [{"coin": "ETH", "side": -1}], "c": [{"coin": "SOL", "side": 1}]}
    res = {x["coin"]: x for x in bm.compare({"ETH": 1, "SOL": 1}, books)}
    assert res["ETH"]["flag"] and res["ETH"]["against"] == 2
    assert not res["SOL"]["flag"] and res["SOL"]["same"] == 1


def test_step_writes_file_and_log(tmp_path, monkeypatch):
    monkeypatch.setattr(bm.time, "sleep", lambda s: None)
    sl = SimpleNamespace(positions={"ETH": Position(qty=1.0, avg=1.0)})
    eng = SimpleNamespace(account=SimpleNamespace(sleeves={"grid": sl}), prices={"ETH": 2.0})
    msg = bm.step(tmp_path, eng, now=1_000_000, post=_post, board=lambda: BOARD)
    assert "Эталоны" in msg
    d = bm.load(tmp_path)
    assert d["vs_main"][0]["coin"] == "ETH" and d["vs_main"][0]["against"] == 1
    assert (tmp_path / bm.LOG).read_text().count("\n") == 2
    assert bm.step(tmp_path, eng, now=1_000_100, post=_post, board=lambda: BOARD) == ""   # раньше 30 мин — тихо
