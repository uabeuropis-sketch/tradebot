"""Учебник трейдера (01.12): главы учебника голосуют в решении мозга и видны в обосновании."""
import random

from tradebot.crypto import textbook
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar

T0 = 1_764_000_000 + 3 * 86400          # среда, день


def _series(n=200, k=0.003, seed=4, start=100.0, vol=0.002):
    rnd, px, out = random.Random(seed), start, []
    for i in range(n):
        px *= 1 + k + rnd.gauss(0, vol)
        out.append(Bar(T0 - (n - i) * 3600, px, px * 1.003, px * 0.997, px))
    return out


def _eng(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL", "BTC"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    e.hist["SOL"] = _series(k=0.003)
    e.hist["BTC"] = _series(k=0.0005, seed=7)
    e.prices = {c: e.hist[c][-1].close for c in ("SOL", "BTC")}
    e.now = T0
    return e


def test_chapters_parsed_and_brief():
    ch = textbook.chapters()
    assert len(ch) >= 18 and "У-9" in ch and "режим" in ch["У-9"][1].lower()
    assert "У-16" in textbook.brief() and len(textbook.brief(2000)) <= 2001


def test_consult_votes_for_trend_long_and_against_short(tmp_path):
    e = _eng(tmp_path)
    px = e.prices["SOL"]
    long_ = {n.split(" (")[0]: v for n, v, _ in textbook.consult(e, "trend", "SOL", 1.0, px)}
    short = {n.split(" (")[0]: v for n, v, _ in textbook.consult(e, "trend", "SOL", -1.0, px)}
    assert long_["учебник У-1"] == 1 and long_["учебник У-6"] == 1 and long_["учебник У-9"] == 1
    assert short["учебник У-1"] == -1 and short["учебник У-6"] == -1 and short["учебник У-9"] == -1
    assert textbook.consult(e, "pairs", "SOL", -1.0, px) == []          # нейтральная книга


def test_add_to_loser_and_loss_streak(tmp_path):
    e = _eng(tmp_path)
    px = e.prices["SOL"]
    p = e.account.sleeves["trend"].pos("SOL")
    p.qty, p.avg = 1.0, px * 1.05
    e.loss_run = {"trend": 3}
    got = {n.split(" (")[0]: (v, w) for n, v, w in textbook.consult(e, "trend", "SOL", 1.0, px)}
    assert got["учебник У-11"][0] == -1 and "убыточной" in got["учебник У-11"][1]
    assert got["учебник У-15"][0] == -1


def test_decision_text_cites_textbook(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKET_SIDE_GUARD", "off")
    e = _eng(tmp_path)
    px = e.prices["SOL"]
    out = e.brain._decide("trend", "SOL", 1.0, px, 1.0, "одобрено", "", {}, {}, [("режим рынка", 1, "рост")], True)
    assert "учебник У-9 (режимы)" in out[3]["text"] and "учебник У-6" in out[3]["text"]
    monkeypatch.setenv("TEXTBOOK_VOICE", "off")
    out = e.brain._decide("trend", "SOL", 1.0, px, 1.0, "одобрено", "", {}, {}, [("режим рынка", 1, "рост")], True)
    assert "учебник" not in out[3]["text"]


def test_new_chapters_funding_expectancy_and_same_side(tmp_path, monkeypatch):
    """02.12: главы У-5 (фандинг), У-14 (ожидание, а не доля плюсов), У-17 (много позиций в одну сторону) голосуют."""
    from tradebot.crypto import crowd
    e = _eng(tmp_path)
    px = e.prices["SOL"]
    monkeypatch.setattr(crowd, "_snap", {"SOL": {"funding_ann": 0.5}})
    sl = e.account.sleeves["ladder"]
    sl.wins, sl.losses, sl.realized = 25, 3, -120.0
    for c in ("A", "B", "C", "D"):
        sl.pos(c).qty, sl.pos(c).avg = 1.0, 1.0
    got = {n.split(" (")[0]: v for n, v, _ in textbook.consult(e, "ladder", "SOL", 1.0, px)}
    assert got["учебник У-5"] == -1 and got["учебник У-14"] == -1 and got["учебник У-17"] == -1
    short = {n.split(" (")[0]: v for n, v, _ in textbook.consult(e, "ladder", "SOL", -1.0, px)}
    assert short["учебник У-5"] == 1 and "учебник У-17" not in short
    monkeypatch.setattr(crowd, "_snap", {})
    assert "учебник У-5" not in {n.split(" (")[0] for n, _, _ in textbook.consult(e, "ladder", "SOL", 1.0, px)}
