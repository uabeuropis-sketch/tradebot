"""04.12 Станислав: вызов только по срочному (деньги, убытки, риск, стопы, обвал); остальное — в папку чекапа."""
from tradebot.crypto import oversight
from tradebot.crypto.oversight import Oversight, severity, urgent


def test_severity_levels():
    red = ("дозор: сделка trend BTC стоила -2.2% счёта (больше 1%)", "мозг не пускает новые входы: исчерпан дневной лимит убытка",
           "дозор: портфель стоит в шорт на 42% счёта, а BTC за 4 ч +3.0% против него",
           "нет новых входов 5 ч — тишина книги", "«Тренд» 3 убыточных сделок подряд (убыток $120)",
           "портфель на паузе: дневной стоп")
    orange = ("нет свежих цен, новые входы остановлены", "«Грид 60%» PEPE лонг застрял: 30 ч, цена против позиции -4%",
              "версия на сервере отстаёт от main 40 мин", "дозор: депозит простаивает 5.0 мин: в работе 7%",
              "счёт за день -2.1% (наш дневной лимит −3%)", "риск-офис · сверка не сходится: grid SUI")
    quiet = ("чекап: «договорённости выполняются на сервере» не выполнено — в работе 7%",
             "очередь тревог: 5 без ответа Центра дольше часа — Т-1 Т-2", "разбор причин: 🔁 Повтор причины (арена): grid",
             "мозг отклонил 10 из 12 заявок за час — причины: против рынка ×10",
             "простой: «Грид 60%» 6 ч не получил ни одного входа")
    for t in red:
        assert severity(t) == "red", t
    for t in orange:
        assert severity(t) == "orange", t
    for t in quiet:
        assert severity(t) == "quiet" and not urgent(t), t


def test_orange_calls_only_when_it_holds(tmp_path):
    ov = Oversight(tmp_path)
    it = ("call", "основной", "нет свежих цен, новые входы остановлены")
    assert not ov.tick([], 1_000_000, every=0, extra=[it])            # 1-я проверка — тихо
    assert not ov.tick([], 1_000_060, every=0, extra=[it])            # 2-я — тихо
    msg = ov.tick([], 1_000_120, every=0, extra=[it])                 # держится 3 проверки подряд — вызов
    assert msg and "Вызов Центра" in msg


def test_idle_below_plan_for_an_hour(tmp_path, monkeypatch):
    monkeypatch.setenv("UTIL_PLAN", "0.15")
    ov = Oversight(tmp_path)
    above = ("call", "основной", "дозор: депозит простаивает 70 мин: в работе 20% капитала (норма ≥ 90%)")
    below = ("call", "основной", "дозор: депозит простаивает 5 мин: в работе 7% капитала (норма ≥ 90%)")
    for i in range(70):                                               # выше плана дня — тихо, сколько бы ни держалось
        assert not ov.tick([], 1_000_000 + i * 60, every=0, extra=[above])
    ov2 = Oversight(tmp_path / "b")
    msgs = [ov2.tick([], 2_000_000 + i * 60, every=0, extra=[below]) for i in range(62)]
    assert not any(msgs[:59]) and any(m and "Вызов Центра" in m for m in msgs[59:])   # ниже плана час — вызов


def test_nonurgent_goes_to_inbox_and_escalates(tmp_path, monkeypatch):
    monkeypatch.setattr(oversight, "ESCALATE_N", 3)
    ov = Oversight(tmp_path)
    msg = ov.tick([], 1_000_000, every=0, extra=[("call", "модель", "чекап: «сделки пересчитаны» не выполнено — 5")])
    assert not msg or "Вызов Центра" not in msg                  # несрочное — без вызова
    assert "сделки пересчитаны" in (tmp_path / "checkup_inbox.csv").read_text()
    msg = ov.tick([], 1_000_060, every=0, extra=[("call", "основной", "мозг не пускает новые входы: исчерпан дневной лимит убытка")])
    assert msg and "Вызов Центра" in msg                          # срочное — вызов
    t, msgs = 1_000_120, []
    for i in range(4):                                            # несрочное мигает: появилось — ушло — появилось
        msgs.append(ov.tick([], t, every=0, extra=[("call", "модель", "очередь тревог: 3 без ответа Центра дольше часа")]))
        ov.tick([], t + 30, every=0, extra=[])
        t += 60
    assert not any(msgs[:2])                                      # первые два раза — тихо, в папку
    assert msgs[2] and "⏫ несрочное повторилось 3 раз" in msgs[2]


def test_red_sensors_btc_crash_and_drawdown(tmp_path):
    """04.12: обвал BTC за час ±8% и просадка от пика 10% — красный вызов сразу."""
    from tests.test_tradedb import _eng
    e, _t0 = _eng(tmp_path)
    btc = e.hist["BTC"][-1].open
    e.prices.update({"BTC": btc * 0.9})                               # −10% за час
    e.peak = e.account.equity(e.prices) / 0.85                         # −15% от пика
    ov = Oversight(tmp_path)
    msg = ov.tick([(e, "основной")], e.now + 60, every=0)
    assert msg and "Вызов Центра" in msg and "обвал: BTC за час" in msg and "просадка от пика" in msg
