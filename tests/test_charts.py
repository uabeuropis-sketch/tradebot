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


def test_chart_request_parsing():
    from tradebot.crypto.panel import chart_request
    assert chart_request("/chart 15") == "15"
    assert chart_request("пришли скрин сделки А-3") == "А-3"
    assert chart_request("Скинь график по сделке №12, пожалуйста") == "12"
    assert chart_request("почему вошли в SOL?") == ""
    assert chart_request("какой график работы у ботов") == ""


def test_chart_on_request_sends_photo_to_asking_chat(tmp_path, monkeypatch):
    from tradebot.crypto import panel as P
    e = _eng(tmp_path)
    e.account.fill("grid", "SOL", 2, 100.0, True, "вход")
    e.account.fill("grid", "SOL", -2, 103.0, True, "выход")
    p = P.CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="", group_id="-100")
    p._call = lambda method, **kw: {}
    sent = []

    class R:
        ok = True
    monkeypatch.setattr(P.requests, "post", lambda url, **kw: sent.append((url.rsplit("/", 1)[-1], kw["data"]["chat_id"])) or R())
    ans = p.reply({"chat": {"id": -100, "type": "supergroup"}, "from": {"id": 2, "first_name": "Сергей"},
                   "text": "бот, пришли скрин сделки 2", "message_id": 5})
    assert ("sendPhoto", -100) in sent or ("sendPhoto", "-100") in sent
    assert "нет в базе" in p.send_trade_chart("99", "-100")


def test_summary_for_beginner_counts_all_fees_and_reasons(tmp_path):
    e = _eng(tmp_path)
    e.account.fill("grid", "SOL", 2, 100.0, True, "грид: уровень 100")
    e.account.fill("grid", "SOL", 2, 99.0, True, "грид: добор")
    e.account.fill("grid", "SOL", -4, 98.0, True, "стоп: цена ушла ниже защиты")
    fills = e.charts[0]["fills"]
    s = charts.summary(fills, "лонг")
    fees = sum(float(f["fee"]) for f in fills)
    assert abs(s["fee"] - fees) < 1e-9 and s["adds"] == 1 and s["invested"] == 398.0
    assert abs(s["result"] - (4 * (98 - 99.5) - fees)) < 0.02 and s["result"] < 0 and s["pct"] < 0
    assert s["why_in"] == "грид: уровень 100" and s["why_out"].startswith("стоп") and s["move"] < 0
    png = charts.render(e.charts[0]["bars"], "SOL", "№3 · тест", fills, "лонг", 97.0, None)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_chart_note_kind():
    from tradebot.crypto.notes import ICONS, chart_ref
    assert chart_ref("outbox/2026-11-29-0900-chart-a98.md") == "А-98"
    assert chart_ref("outbox/2026-11-29-0900-chart-15.md") == "15"
    assert chart_ref("outbox/2026-11-29-0900-note.md") is None and "chart" in ICONS


def test_photo_burst_sends_biggest_as_pictures_rest_as_one_text(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HARD", "off")     # шесть сделок подряд по одной монете в учебной пачке; свод — test_codex.py
    import importlib.util
    import sys
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("run_crypto", Path(__file__).parent.parent / "scripts" / "run_crypto.py")
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    e = _eng(tmp_path)
    for k in range(6):
        e.account.fill("grid", "SOL", 1, 100.0, True, "вход")
        e.account.fill("grid", "SOL", -1, 100.0 + k, True, "выход")
    assert len(e.charts) == 6

    class P:
        texts, photos = [], []

        def send(self, t):
            self.texts.append(t)

        def send_photo(self, png, cap):
            self.photos.append(cap)
            return len(self.photos) != 2          # вторую Телеграм «не принял» — уйдёт текстом
    p = P()
    rc.send_charts(p, [e])
    assert len(p.photos) == 4 and "Закрыто сразу 6" in p.texts[0] and len(p.texts) == 2
    assert not e.charts


def test_send_photo_waits_on_429(tmp_path, monkeypatch):
    from tradebot.crypto import panel as P
    e = _eng(tmp_path)
    p = P.CryptoPanel(e, token="x", chat_id="1", partner_ids="", viewer_ids="", group_id="-100")
    seq = []

    class R:
        def __init__(self, code):
            self.status_code, self.ok = code, code == 200

        def json(self):
            return {"parameters": {"retry_after": 1}}
    monkeypatch.setattr(P.requests, "post", lambda url, **kw: seq.append(1) or R(429 if len(seq) == 1 else 200))
    monkeypatch.setattr(P.time, "sleep", lambda s: None)
    assert p.send_photo(b"png", "x") and len(seq) == 2
def test_trade_card_has_review_block(tmp_path):
    e = _eng(tmp_path)
    e.account.fill("grid", "SOL", 2, 100.0, True, "вход")
    e.account.fill("grid", "SOL", -2, 103.0, True, "выход")
    j = e.charts[0]
    rv = j.get("review")
    assert rv and rv.get("lesson")
    assert charts._review_height(rv) > 1 and charts._review_height(None) == 0
    png = charts.render(j["bars"], j["coin"], j["title"], j["fills"], j["side"], review=rv)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert charts.load_review(tmp_path, "2") is not None


def test_charts_go_in_background_thread(tmp_path):
    """04.12: картинки уходят своим потоком, цикл цен их не ждёт; пока пачка уходит, новая не стартует."""
    import importlib.util
    import threading
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("rc_bg", Path(__file__).resolve().parents[1] / "scripts" / "run_crypto.py")
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    gate, done = threading.Event(), []

    def slow(panel, engines):
        gate.wait(5)
        done.append(1)
    rc.send_charts = slow
    assert rc.send_charts_bg(None, []) is True       # вернулось сразу, рисование в потоке
    assert rc.send_charts_bg(None, []) is False      # прошлая пачка ещё уходит
    gate.set()
    rc._CHARTS_T.join(5)
    assert done == [1]
