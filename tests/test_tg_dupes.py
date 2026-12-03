import json

from tradebot.crypto import alertq
from tradebot.crypto.panel import DUP_MAX, dup_blocked


def test_same_message_suppressed_after_limit_and_alerts_center(tmp_path):
    msg = "🏟 Арена: монеты без свечей на Coinbase пропущены: KAS, TRX, XMR"
    t = 1_800_000_000.0
    got = [dup_blocked(tmp_path, msg, t + i * 90) for i in range(DUP_MAX + 3)]
    assert got[:DUP_MAX] == [False] * DUP_MAX and all(got[DUP_MAX:])
    rows = alertq.load(tmp_path)["rows"]
    assert len(rows) == 1 and "повторы гашу" in rows[0]["text"]       # звоночек один раз, не на каждый повтор
    # переживает перезапуск: память в файле
    assert json.loads((tmp_path / "tg_dupes.json").read_text())


def test_numbers_do_not_make_message_new_and_hour_resets(tmp_path):
    t = 1_800_000_000.0
    for i in range(DUP_MAX):
        assert not dup_blocked(tmp_path, f"цена {100 + i}", t + i)
    assert dup_blocked(tmp_path, "цена 555", t + 10)
    assert not dup_blocked(tmp_path, "цена 1", t + 3700)                # через час — снова можно
    assert not dup_blocked(tmp_path, "другое сообщение", t + 11)
