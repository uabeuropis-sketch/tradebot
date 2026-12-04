"""04.12: недостача исполнения Bybit против цены бумаги (разрыв бумага +$42 / Bybit −$89 после сброса)."""
from tradebot.crypto.bybit_mirror import BybitDemoMirror, _base_cid, shortfall


def test_shortfall_sign():
    assert shortfall("Buy", 100.0, 100.5, 2) == 1.0          # купили дороже бумаги — потеря
    assert shortfall("Sell", 100.0, 99.5, 2) == 1.0          # продали дешевле — потеря
    assert shortfall("Sell", 100.0, 100.5, 2) == -1.0        # продали дороже — выигрыш


def test_base_cid_matches_retries_and_market_rest():
    cid = "mrc-8993-ETH-cta.in.half.na"
    assert _base_cid(cid) == _base_cid(cid + "-r1") == _base_cid((cid[:30] + "-mkt")[:36])
    assert _base_cid((cid[:32] + "-r1")[:36]) == _base_cid(cid)
    assert _base_cid(((cid[:32] + "-r1")[:30] + "-mkt")[:36]) == _base_cid(cid)


def test_tca_reports_shortfall(tmp_path):
    m = BybitDemoMirror.__new__(BybitDemoMirror)
    m.sd, m.name, m.stat = tmp_path, "bybit", {}
    m._remember_px("mrc-1-ETH-grd.in.half.na", 1500.0)
    rows = [{"execType": "Trade", "orderLinkId": "mrc-1-ETH-grd.in.half.na-mkt", "side": "Sell",
             "execPrice": "1497", "execQty": "0.5", "execFee": "0.4", "execValue": "748.5", "isMaker": "false",
             "symbol": "ETHUSDT"}]
    m._req = lambda *a, **k: {"list": rows, "nextPageCursor": ""}
    out = m.tca(now=2_000_000_000)
    assert out["shortfall_usd"] == 1.5 and out["shortfall_top"] == {"ETHUSDT": 1.5}
    assert out["shortfall_bp"] == round(1.5 / 748.5 * 1e4, 2)
