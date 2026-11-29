"""В-2: картинка закрытой сделки (свечи, вход, выход, подпись)."""
from tradebot.crypto import charts
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar


def _eng(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=True)
    t0 = 1_764_000_000 - 1_764_000_000 % 3600
    e.hist["SOL"] = [Bar(t0 + i * 3600, 100 + i * 0.1, 101 + i * 0.1, 99 + i * 0.1, 100.5 + i * 0.1) for i in range(60)]
    e.now = t0 + 59 * 3600
    return e


def test_main_close_goes_as_chart_with_caption(tmp_path):
    e = _eng(tmp_path)
    e.account.fill("grid", "SOL", 2, 100.0, True, "грид: уровень 100")
    e.account.fill("grid", "SOL", -2, 103.0, True, "грид: продажа на +2%")
    assert len(e.charts) == 1 and not any("Закрыта" in x for x in e.events)
    j = e.charts[0]
    png = charts.render(j["bars"], j["coin"], j["title"], j["fills"], j["side"], 98.0, 104.0)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 5000
    cap = charts.caption(j["text"], j["fills"])
    assert "Закрыта" in cap and "вход: грид: уровень 100" in cap and len(cap) <= 1024


def test_open_and_off_switch_stay_text(tmp_path, monkeypatch):
    e = _eng(tmp_path)
    e.account.fill("grid", "SOL", 2, 100.0, True, "вход")
    assert not e.charts and any("Открыта" in x for x in e.events)
    monkeypatch.setattr(charts, "TRADE_CHARTS", False)
    e.account.fill("grid", "SOL", -2, 103.0, True, "выход")
    assert not e.charts and any("Закрыта" in x for x in e.events)


def test_send_photo_goes_to_group(tmp_path, monkeypatch):
    from tradebot.crypto import panel as P
    e = _eng(tmp_path)
    p = P.CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="", group_id="-100")
    calls = []

    class R:
        ok = True
    monkeypatch.setattr(P.requests, "post", lambda url, **kw: calls.append(kw["data"]["chat_id"]) or R())
    assert p.send_photo(b"png", "подпись") and calls == ["-100"]
