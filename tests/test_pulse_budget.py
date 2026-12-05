"""04.12 аудит: повтор того же красного пункта не тратит срочный бюджет ИИ каждые 30 мин."""
from tradebot.crypto import pulse


class FakeThinker:
    def __init__(self):
        self.st = {}
        self.calls = []

    def enabled(self):
        return True

    def ask(self, kind, key, case, now, target=None, prio=None):
        if any(k == key for k, _ in self.calls):
            return False
        self.calls.append((key, prio))
        return True


def test_first_red_urgent_then_paced():
    th = FakeThinker()
    t0 = 1796352000.0
    pulse.act(th, "Т4", "загрузка", "в рынке 4%", t0)
    pulse.act(th, "Т4", "загрузка", "в рынке 4%", t0 + 1800)        # тот же 3-часовой ключ — не спрашиваем
    pulse.act(th, "Т4", "загрузка", "в рынке 4%", t0 + 3 * 3600)    # новый ключ — уже по темпу, не срочно
    assert [p for _, p in th.calls] == [1, 2]


def test_other_code_still_urgent():
    th = FakeThinker()
    t0 = 1796352000.0
    pulse.act(th, "Т4", "загрузка", "x", t0)
    pulse.act(th, "Т8", "стопы", "x", t0 + 60)
    assert [p for _, p in th.calls] == [1, 1]


def test_center_queue_point_does_not_wake_brain_or_make_new_alert(tmp_path, monkeypatch):
    """05.12 (Т-1210/1211/1218/1219): красный Т10 «тревоги без ответа» будил ИИ мозга и слал строку, которая сама
    становилась новой тревогой в очереди. Пункт Центра пишется только в журнал."""
    from tradebot.crypto import autocheck
    th = FakeThinker()
    assert "не тратим" in pulse.act(th, "Т10", "тревоги", "без ответа 5", 1796352000.0)
    assert th.calls == []
    monkeypatch.setattr(autocheck, "items", lambda sd, eng, now: [
        {"code": "Т10", "name": "тревоги", "detail": "без ответа 5", "ok": False},
        {"code": "Т8", "name": "стопы", "detail": "позиция без стопа", "ok": False}])
    p = pulse.Pulse.__new__(pulse.Pulse)
    p.dir, p.seen, p.acts, p.persist = tmp_path, {}, [], False
    out = p._full(type("E", (), {"cfg": None})(), 1796352000.0, th)
    assert len(out) == 1 and "Т8" in out[0]
    assert [k for k, _ in th.calls] == ["pulse-Т8-166328"]
