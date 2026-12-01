"""Лестница стратегий и распределитель (allocator.py, 01.12)."""
from tradebot.crypto import allocator as a


def _journal(tmp_path, rows):
    p = tmp_path / "j.csv"
    lines = ["time_utc,bot,coin,side,qty,price,notional,fee,realized_pnl,reason"]
    for t, bot, pnl in rows:
        lines.append(f"{t}T12:00:00+00:00,{bot},BTC,sell,1,1,1,0.10,{pnl},x")
    p.write_text("\n".join(lines) + "\n")
    return p


def _days(n, start=1):
    return [f"2026-12-{d:02d}" for d in range(start, start + n)]


def test_steady_winner_climbs_and_loser_is_switched_off(tmp_path):
    rows = []
    for i, d in enumerate(_days(20)):
        for _ in range(3):
            rows.append((d, "good", 30.0 + (i % 3) * 5))
        rows.append((d, "good", -10.0))
        rows.append((d, "bad", -60.0))
    dm, cl = a.daily_pnl(_journal(tmp_path, rows))
    g = a.stats(dm["good"], cl["good"], "2026-12-20")
    b = a.stats(dm["bad"], cl["bad"], "2026-12-20")
    assert a.stage(g)[0] == 2 and not a.broken(g)
    assert a.stage(b)[0] == 0 and a.broken(b)
    w = a.allocate({"good": g, "bad": b})
    assert w == {"good": 1.0}


def test_open_losing_position_counts():
    """Лесенка: все плюсы закрыты, минус открыт — без открытой позиции стратегия выглядит идеальной."""
    dm = {d: 20.0 + (i % 3) * 5 for i, d in enumerate(_days(15))}
    closes = [20.0] * 40
    clean = a.stats(dm, closes, "2026-12-15")
    real = a.stats(dm, closes, "2026-12-15", open_usd=-400.0, open_worst=-400.0)
    assert a.stage(clean)[0] == 2
    assert real["worst"] < -0.015 and a.stage(real)[0] < 2


def test_weights_are_clamped_and_hybrid_needs_low_corr():
    import math
    s = {}
    for k, ph in (("x", 0.0), ("y", math.pi), ("z", 0.0)):
        s[k] = a.stats({f"2026-12-{d:02d}": 50 + 40 * math.sin(d + ph) for d in range(1, 21)}, [1.0] * 40, "2026-12-20")
    w = a.allocate(s)
    assert abs(sum(w.values()) - 1) < 1e-9 and all(a.MIN_W - 1e-9 <= v <= a.MAX_W + 1e-9 for v in w.values())
    pairs = [h["pair"] for h in a.hybrids(s)]
    assert ("x", "y") in pairs and ("x", "z") not in pairs      # x и z ходят вместе — не гибрид
