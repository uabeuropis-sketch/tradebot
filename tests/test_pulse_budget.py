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
