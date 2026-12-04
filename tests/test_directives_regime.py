"""04.12: запрет стороны из директивы снимается сам, когда режим рынка сменился."""
from tradebot.crypto.directives import Book


def test_side_ban_expires_on_regime_change(tmp_path):
    b = Book(tmp_path)
    b.add("основной", "grid", "*", "no_short", "24", "рынок растёт, шорты сетки теряют", 0.0, regime=1)
    b.add("основной", "trend", "*", "half", "24", "проверка половины размера тренда", 0.0, regime=1)
    q, notes, refuse = b.apply(10.0, "grid", "BTC", -1.0, False, regime=1)
    assert q == 0 and refuse
    q, notes, refuse = b.apply(20.0, "grid", "BTC", -1.0, False, regime=0)     # режим сменился — запрет снят
    assert q == -1.0 and not refuse and any("снята" in n for n in notes)
    assert abs(b.apply(30.0, "trend", "BTC", 1.0, False, regime=0)[0] - 0.5) < 1e-12   # «вдвое» не по стороне — живёт


def test_old_directive_without_regime_gets_first_seen(tmp_path):
    b = Book(tmp_path)
    b.add("основной", "grid", "*", "no_short", "24", "старая директива без режима", 0.0)
    assert b.apply(1.0, "grid", "BTC", -1.0, False, regime=-1)[2]                # запомнил режим −1, запрет действует
    assert not b.apply(2.0, "grid", "BTC", -1.0, False, regime=0)[2]             # сменился — снят
