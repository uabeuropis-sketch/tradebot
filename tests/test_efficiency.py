from tradebot.crypto import efficiency as ef
from tradebot.crypto.market import Bar


def rec(side="лонг", avg=100.0, ex=101.0, mfe=0.03, mae=-0.005, atr=0.01, pnl=10.0, usd=1000.0, tid="1", base="trend"):
    return {"id": tid, "bot": base, "base": base, "coin": "ETH", "side": side, "avg_entry": avg, "exit_price": ex,
            "pnl": pnl, "pnl_pct": pnl / usd, "usd_max": usd, "inside": {"mfe_pct": mfe, "mae_pct": mae},
            "context": {"atr_pct": atr}, "close_utc": "2026-12-01T00:00:00+00:00"}


def test_gave_back_profit():
    g = ef.grade(rec(ex=100.2, mfe=0.04))
    assert g["verdict"] == "отдали прибыль"
    assert abs(g["reach"] - 0.025) < 1e-9          # 4% лучшего − 1.5 диап. скользящего
    assert g["left_usd"] > 20 and g["fix"] == "ведение"


def test_bad_entry():
    g = ef.grade(rec(ex=98.0, mfe=0.002, mae=-0.02, pnl=-20))
    assert g["verdict"] == "не надо было входить" and g["fix"] == "вход"


def test_good_capture_and_short_side():
    g = ef.grade(rec(side="шорт", avg=100, ex=97, mfe=0.035, pnl=30))
    assert g["got"] > 0.029 and g["verdict"] == "взяли хорошо"


def test_early_exit_seen_after():
    r = rec(ex=101.0, mfe=0.012)
    assert ef.grade(r)["verdict"] != "вышли рано"
    g = ef.grade(r, {"best": 0.04, "last": 0.03}, "через 24 ч")
    assert g["verdict"] == "вышли рано" and g["left"] > 0.02


def test_stop_saved():
    g = ef.grade(rec(ex=98.5, mfe=0.008, pnl=-15), {"best": 0.001, "last": -0.03}, "через 24 ч")
    assert g["verdict"] == "выход спас"


def test_book_learns_trail_and_hint(tmp_path):
    b = ef.Book(tmp_path)
    for i in range(12):
        b.add(rec(ex=100.2, mfe=0.04, tid=str(i)), 1000.0 + i)
    assert b.trail("trend") == 1.0                    # всё время отдаём прибыль → стоп ближе
    assert "отдали прибыль" in b.hint("trend")
    assert (tmp_path / "efficiency.csv").exists()
    assert "trend" in b.text()
    b.save(force=True)                                # 03.12: запись отложенная (не чаще раза в 20 с) — дописываем
    b2 = ef.Book(tmp_path)                            # переживает перезапуск
    assert len(b2.last) == 12 and len(b2.pending) == 12


def test_book_review_after_6h(tmp_path):
    b = ef.Book(tmp_path)
    r = rec(ex=101.0, mfe=0.012)
    b.add(r, 0.0)
    t0 = b.pending["1"]["t_out"]
    hist = {"ETH": [Bar(int(t0 + h * 3600), 101, 101 + h, 100.5, 101 + h) for h in range(1, 7)]}
    out = b.tick(hist, t0 + 6 * 3600 + 1)
    assert out and out[0][1]["stage"] == "через 6 ч" and out[0][1]["verdict"] == "вышли рано"
    assert "1" in b.pending                           # ждёт ещё 24 ч
    assert ef.review_text(out[0][0], out[0][1], out[0][2]).startswith("🔁")


def test_story_and_importance():
    r = rec(ex=100.2, mfe=0.04, pnl=-25)
    r["brain_review"] = {"desks": {"вход": {"score": 0.4, "note": "по тренду"}}, "verdict": "средняя"}
    g = ef.grade(r)
    s = ef.story(r, g, None, "опыт")
    for part in ("1) До входа", "2) Внутри сделки", "3) Почему прибыль", "4) Что сказал каждый отдел", "5) Вывод"):
        assert part in s
    assert ef.important(r, g).startswith("крупный минус")
    assert ef.important(rec(pnl=1.0, usd=100, mfe=0.011, ex=101.0), ef.grade(rec(pnl=1.0, usd=100, mfe=0.011, ex=101.0))) == ""


def test_thinker_budget_priority(tmp_path):
    from tradebot.crypto.think import Thinker
    t = Thinker(tmp_path, persist=False, call=lambda s, u: ("{}", 0.0))
    t.st.update(day="1970-01-01", spent=3.0)                       # 75% бюджета уже потрачено
    assert not t.ask("сделка: обоснование", "k1", "c", 0.0)       # разбор ждёт
    t.st.update(spent=3.0)
    assert t.ask("убыточная сделка", "k2", "c", 0.0)              # срочное — пока есть деньги


def test_book_save_is_throttled(tmp_path, monkeypatch):
    """03.12 12:09 UTC: арена закрыла ~2000 сделок за проход, книга писала 4 МБ на каждую — цикл стоял 16 минут."""
    monkeypatch.setenv("STATE_SAVE_MIN_S", "3600")
    b = ef.Book(tmp_path)
    writes = []
    real = type(tmp_path).replace
    monkeypatch.setattr(type(tmp_path), "replace", lambda self, t: (writes.append(1), real(self, t))[1])
    for i in range(50):
        b.add(rec(ex=100.2, mfe=0.04, tid=str(i)), 1000.0 + i)
    assert len(writes) == 1                           # первая запись сразу, остальные отложены
    b.flush()
    assert len(writes) == 1                           # интервал не прошёл — flush тоже ждёт
    monkeypatch.setenv("STATE_SAVE_MIN_S", "0")
    b.flush()
    assert len(writes) == 2 and len(ef.Book(tmp_path).pending) == 50


def test_dust_trades_never_judge_a_bot(tmp_path):
    """№629: sch_pairs_rev выключен правом мозга по «9 из 9 не надо было входить» — все девять были пылью ($0,1–0,19,
    размер от капитала рукава до PR 475). Класс: суд над стратегией по сделкам сломанного размера. Пыль (< MIN_OPEN_USD)
    не попадает в оценки бота (rows/stats); настоящая сделка того же бота — попадает."""
    from tradebot.crypto.efficiency import Book
    b = Book(tmp_path, persist=False)
    base = {"bot": "sch_pairs_rev", "base": "sch_pairs_rev", "coin": "DOGE", "side": "лонг", "avg_entry": 1.0,
            "exit_price": 0.99, "pnl_pct": -0.01, "inside": {"mfe_pct": 0.0, "mae_pct": -0.01},
            "context": {"atr_pct": 0.01}, "close_utc": "2026-12-04T18:00:00+00:00", "hold_h": 1}
    for i in range(9):
        b.add(dict(base, id=f"d{i}", usd_max=0.14, pnl=-0.0014), 1.0)
    assert b.stats(b.rows("sch_pairs_rev"))["n"] == 0
    b.add(dict(base, id="real", usd_max=300.0, pnl=-3.0), 2.0)
    s = b.stats(b.rows("sch_pairs_rev"))
    assert s["n"] == 1 and s["wrong"] == 1.0
