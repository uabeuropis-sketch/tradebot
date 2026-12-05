"""01.12 вечер: основной 13 ч без входов, а надзор молчал — теперь это вызов Центра."""
import csv

from tradebot.crypto import oversight

T = 1_796_160_000.0


def _write(p, rows):
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "bot", "coin", "side", "asked_usd", "approved_usd", "verdict", "why", "bot_basis"])
        for t, bot, v, why in rows:
            w.writerow([oversight._iso(t), bot, "SOL", "buy", 10, 0, v, why, ""])


def test_starved_bot_found_and_approved_bot_not(tmp_path):
    p = tmp_path / "decisions.csv"
    rows = [(T - 600 * i, "grid", "отклонено", "пауза после серии убытков") for i in range(5)]
    rows += [(T - 600, "trend", "отклонено", "нет места"), (T - 300, "trend", "одобрено", ""),
             (T - 200, "trend", "отклонено", "нет места"), (T - 100, "breakout", "выход", "")]
    rows += [(T - 5 * 3600, "breakout", "отклонено", "старое")] * 4
    _write(p, rows)
    out = oversight.starved(p, T, 3)
    assert set(out) == {"grid"}
    assert out["grid"] == (5, "пауза после серии убытков")


def test_no_capital_starve_is_quiet_not_a_call():
    """04.12 №570: «у бота нет капитала» — решение распределителя кошелька, не инцидент."""
    assert oversight.starve_level("нельзя поставить стоп: у бота нет капитала — без стопа не входим") == "watch"
    # 05.12 серия — мандат реестра (правило 8 / опись №10): отказ по устройству, тихо; сбой данных — вызов
    assert oversight.starve_level("пауза после серии убытков") == "watch"
    assert oversight.starve_level("нет свежих цен") == "call"


def test_mandate_refusals_are_quiet():
    """04.12 №607: отказ по мандату стороны/режима рукава — по устройству, не вызов Центра."""
    assert oversight.starve_level("учебный кошелёк: Выкуп пролива открывает только шорт") == "watch"
    assert oversight.starve_level("учебный кошелёк: Сетка в шорт не для режима «рост» — мозг её сейчас не включает") == "watch"
    assert oversight.starve_level("книга режимов: сетка не входит в режиме «падение»") == "watch"
    assert oversight.starve_level("директива Центра Ц-75: не входить в шорт — отсев по ожиданию") == "call"


def test_reject_by_design_is_watch():
    """04.12 №611: «29 из 29 — книга режимов ×18, учебный рукав без доли ×11» — отказы по устройству, наблюдение."""
    r = "мозг отклонил 29 из 29 заявок за час — причины: книга режимов ×18, учебный рукав без доли ×11"
    assert oversight.reject_level(r, "call") == "watch"
    assert oversight.reject_level("мозг отклонил 28 из 28 заявок за час — причины: нет места для риска ×21", "call") == "watch"
    r2 = "мозг отклонил 12 из 12 заявок за час — причины: директива Центра Ц-74 ×5, закон Т-2 ×5, нельзя поставить стоп ×1"
    assert oversight.reject_level(r2, "call") == "call"


def test_opposing_position_law_is_by_design_not_a_call():
    """№623/№627: бот без входов из-за закона Д-66 «встречную позицию не открываю» — устройство, а не сбой: тихо.
    Сторож класса «законный отказ зовёт Центра»: текст отказа мозга о встречной позиции всегда в BY_DESIGN."""
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "tradebot/crypto/brain.py").read_text()
    assert re.search(r"встречную позицию не открываю", src)
    assert oversight.starve_level("конфликт: другие боты держат шорт по SKY, встречную позицию не открываю") == "watch"
    assert oversight.starve_level("закон Т-2: против рынка") == "call"


def test_brain_bot_off_right_is_by_design_not_a_call():
    """№629: «мозг выключил бота (П-69)» — право мозга bot_off со сроком (rights.py) сработало как задумано: простой
    такого бота — в папку чекапа, без вызова Центра. Текст отказа в brain.py обязан совпадать с BY_DESIGN."""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "tradebot/crypto/brain.py").read_text()
    assert "мозг выключил бота (" in src
    assert oversight.starve_level("мозг выключил бота (П-69): 9 из 9 входов «не надо было входить»") == "watch"


def test_starve_and_reject_share_one_by_design_list():
    """№630: «нет места для риска» молчал в «мозг отклонил N из N», но звал Центра в «простой бота» — два списка
    одного смысла разошлись. Класс: законный отказ тих в одном вызове и громок в другом. Любая причина, тихая для
    reject_level, тиха и для starve_level."""
    for q in oversight.REJECT_QUIET + oversight.BY_DESIGN:
        assert oversight.starve_level(q + ": подробности") == "watch", q
    assert oversight.starve_level(
        "нет места для риска: дневной риск учебного кошелька $65 из $45 (15% VaR счёта)") == "watch"


def test_every_law_and_mandate_gate_of_owners_is_quiet_data_calls():
    """№642: законный отказ из реестра owners.HARD_GATES («нога нейтральной пары $0 < $200») звал Центра 3 ч без
    действия — списки надзора вели руками. Сторож: КАЖДЫЙ закон/мандат реестра тих, сбой данных — вызов."""
    from tradebot.crypto.owners import HARD_GATES, DATA
    for k, (lvl, _, _) in HARD_GATES.items():
        if "{" in k or not k.strip():
            continue
        why = k + " (пример причины)"
        if lvl == DATA:
            assert oversight.starve_level(why) == "call", k
        elif k in oversight.CALL_ANYWAY:
            assert oversight.starve_level(why) == "call", k
        else:
            assert oversight.starve_level(why) == "watch", k
    assert oversight.starve_level("нога нейтральной пары $0 < $200: комиссии съедят доход, рукав не торгует "
                                  "(край «гэп-стресс SEI»)") == "watch"


def test_reject_summary_and_starve_share_one_quiet_list():
    """№643: «мозг отклонил 16 из 16 — кошелёк не дублирует ядро ×7, шок у BTC ×6, учебный кошелёк ×3» звал Центра,
    хотя все три — мандаты распределителя; второй вызов надзора проверял свой короткий список. Сторож: оба вызова
    тихи по одному списку, сбой данных и законы из CALL_ANYWAY — по-прежнему вызов."""
    rej = "основной: мозг отклонил 16 из 16 заявок за час — причины: кошелёк не дублирует ядро ×7, шок у BTC ×6, учебный кошелёк ×3"
    assert oversight.reject_level(rej, "call") == "watch"
    for k in oversight.quiet_reasons():
        if k.strip() and k not in oversight.CALL_ANYWAY:
            assert oversight.reject_level(f"мозг отклонил 3 из 3 — причины: {k.strip()} ×3", "call") == "watch", k
    assert oversight.reject_level("мозг отклонил 5 из 5 — причины: нет свежих цен ×5", "call") == "call"
    assert oversight.reject_level("мозг отклонил 5 из 5 — причины: шок у BTC ×3, против рынка ×2", "call") == "call"


def test_lawful_refusal_escalates_to_call_after_escalate_h(tmp_path):
    """Методичка тревог 05.12: законный отказ тих 3 ч, но держит бота ESCALATE_H (6 ч) — вызов «застрял законный
    отказ»: закон или мандат мог застрять, а тишина не должна прятать это дольше. Сторож предохранителя."""
    import json
    from tests.test_tradedb import _eng
    e, _ = _eng(tmp_path)
    now = 40_000
    why = "кошелёк не дублирует ядро: ядро уже держит шорт по BNB — рукав берёт другие монеты"
    _write(tmp_path / "decisions.csv",
           [(now - 1800 * i, "sch_grid_short", "отклонено", why) for i in range(13)])     # 6 ч подряд
    ov = oversight.Oversight(tmp_path)
    for k in range(oversight.ORANGE_RUN):                  # оранжевый: вызов, если держится ORANGE_RUN проверок подряд
        ov.tick([(e, "основной")], now + 300 * k)
    items = json.loads((tmp_path / "oversight.json").read_text())["items"]
    esc = [i for i in items if "застрял законный отказ" in i["text"]]
    assert esc and esc[0]["level"] == "call"
    assert all(i["level"] == "watch" for i in items if i["text"].startswith("основной: простой: «") and "3 ч" in i["text"])
    # 3 ч — без эскалации
    _write(tmp_path / "decisions.csv", [(now - 1800 * i, "sch_grid_short", "отклонено", why) for i in range(5)])
    oversight.Oversight(tmp_path).tick([(e, "основной")], now + 900)
    items = json.loads((tmp_path / "oversight.json").read_text())["items"]
    assert not any("застрял законный отказ" in i["text"] for i in items)


def test_main_reason_is_judged_by_reason_class_not_full_text(tmp_path):
    """Вызов №649: «шок у BTC: <монета> — ход N» дробился по монетам, и постоянный текст «пауза после серии убытков»
    меньшинства (24 из 1064) выходил в «чаще всего» — простой судили по меньшинству. Сторож класса: главная причина —
    по классу (до двоеточия) во всех местах: надзор (starved) и мозг (blocked, starved)."""
    from collections import Counter
    from tradebot.crypto import oversight
    c = Counter({f"шок у BTC: {m} — свой ход 5 диапазона": 7 for m in ("SOL", "XRP", "ICP", "AVAX", "ADA")})
    c["пауза после серии убытков"] = 24
    top = oversight.top_reason(c)
    assert top.startswith("шок у BTC") and oversight.starve_level(top) == "watch"
    p = tmp_path / "decisions.csv"
    rows = ["time_utc,bot,coin,side,asked_usd,approved_usd,verdict,why,bot_basis"]
    for i in range(40):
        rows.append(f"2026-12-05T04:{i:02d}:00+00:00,grid,SOL,sell,10,0,отклонено,шок у BTC: C{i} — свой ход 5,")
    for i in range(10):
        rows.append(f"2026-12-05T04:{i:02d}:30+00:00,grid,SOL,sell,10,0,отклонено,пауза после серии убытков,")
    p.write_text("\n".join(rows) + "\n")
    now = oversight._ts("2026-12-05T04:50:00+00:00")
    n, why = oversight.starved(p, now, 3)["grid"]
    assert n == 50 and why.startswith("шок у BTC")
    import inspect
    from tradebot.crypto import brain
    src = inspect.getsource(brain.Brain.blocked) + inspect.getsource(brain.Brain.starved)
    assert "most_common(1)[0][0]" not in src


def test_dated_refusal_does_not_escalate(tmp_path):
    """Вызов №647: «мозг выключил бота (П-69)» — право со своим сроком (rights.until, автооткат); предохранитель
    «застрял законный отказ» по нему не зовёт, иначе вызов висит открытым до конца срока (Е1 красный)."""
    import json
    from tests.test_tradedb import _eng
    e, _ = _eng(tmp_path)
    now = 40_000
    why = "мозг выключил бота (П-69): 9 из 9 входов «не надо было входить»"
    _write(tmp_path / "decisions.csv", [(now - 1800 * i, "sch_pairs_rev", "отклонено", why) for i in range(13)])
    ov = oversight.Oversight(tmp_path)
    for k in range(oversight.ORANGE_RUN):
        ov.tick([(e, "основной")], now + 300 * k)
    items = json.loads((tmp_path / "oversight.json").read_text())["items"]
    assert not any("застрял законный отказ" in i["text"] for i in items)


def test_every_refusal_alarm_uses_the_one_quiet_list():
    """Методичка тревог: все места, которые поднимают тревогу по отказам мозга, судят законность одной мерой
    oversight.starve_level (один список quiet_reasons): надзор, пульс Т5 (autocheck), сторож запуска, риск-офис
    «капитал простаивает» (engine). Новое место со своим списком — упадёт здесь (вызовы №625, №643, Т-993, Т-1002)."""
    import inspect
    from tradebot.crypto import autocheck, engine, launchwatch
    assert "starve_level" in inspect.getsource(autocheck.items)
    assert "starve_level" in inspect.getsource(launchwatch)
    src = inspect.getsource(engine)
    i = src.find("капитал простаивает: мозг отказал")
    assert i > 0 and "starve_level(why)" in src[i - 900:i]


def test_call_key_ignores_the_sample_of_the_main_reason():
    """Вызовы №650 → №651: «застрял законный отказ … чаще всего «шок у BTC: SOL — …»» и то же с SEI — одна беда.
    Сторож класса: ключ вызова зависит от класса главной причины, а не от монеты/цифр в её примере, для обоих
    текстов с «чаще всего» (простой бота и «мозг отклонил N из N»)."""
    k = oversight._key
    tpl = "основной: застрял законный отказ: «Грид 2%» 6 ч без входов — отклонено {n} заявок, чаще всего «{w}». Проверить, не застрял ли сам закон или мандат."
    a = k(tpl.format(n=295, w="шок у BTC: SOL — свой ход 5.7 диапазона за сутки; сетка в шоке работает только н"))
    b = k(tpl.format(n=339, w="шок у BTC: SEI — свой ход 3.8 диапазона за сутки; сетка в шоке работает только н"))
    c = k(tpl.format(n=339, w="нет места для риска: общий риск счёта"))
    assert a == b and a != c
    tpl2 = "основной: мозг отклонил {n} из {n} заявок, чаще всего «{w}». Проверить, верна ли причина."
    assert k(tpl2.format(n=5, w="шок у BTC: SOL — ход 5")) == k(tpl2.format(n=9, w="шок у BTC: ADA — ход 2"))


def test_one_minority_refusal_does_not_call_and_reason_order_keeps_the_key():
    """Вызовы №653 и №655: 26 из 26 законных отказов и один «против рынка» звали Центра, а смена порядка и чисел
    причин давала новый номер каждые 6 минут. Сторож: меньшинство (<33% отказов) не зовёт; ключ — без списка причин."""
    a = "мозг отклонил 14 из 14 заявок за час — причины: кошелёк не дублирует ядро ×9, шок у BTC ×4, против рынка ×1"
    b = "мозг отклонил 26 из 26 заявок за час — причины: шок у BTC ×16, кошелёк не дублирует ядро ×9, против рынка ×1"
    assert oversight.reject_level(a, "call") == "watch" and oversight.reject_level(b, "call") == "watch"
    assert oversight.reject_level("мозг отклонил 6 из 6 — причины: шок у BTC ×4, против рынка ×2", "call") == "call"
    assert oversight._key("основной: " + a) == oversight._key("основной: " + b)


def test_idle_deposit_held_by_lawful_refusals_is_not_a_call():
    """Вызов №656 + правка аудитора: «депозит простаивает» молчит, только если ≥67% отказов — базовые законы (LAW
    в owners.HARD_GATES). «Шок у BTC», «кошелёк не дублирует ядро», «нет места» — стопоры: простой из-за них = вызов."""
    t = ("дозор: депозит простаивает 16.2 мин: в работе 77% риск-бюджета (норма ≥ 90%). Отказы за час: grid: шок у BTC "
         "×1892; sch_grid_short: кошелёк не дублирует ядро ×1004; grid: нет места ×23; grid: против рынка ×8")
    assert not oversight.idle_lawful(t)      # стопоры и мандаты — не законы: простой из-за них = недогрузка, вызов
    assert oversight.idle_lawful("депозит простаивает 20 мин: в работе 60%. Отказы за час: grid: нельзя поставить стоп ×40; "
                                 "trend: закон Т-2 ×10; grid: шок у BTC ×5")
    assert not oversight.idle_lawful("депозит простаивает 20 мин: в работе 40%. Отказы за час: grid: нет свежих цен ×30")
    assert not oversight.idle_lawful("депозит простаивает 20 мин: в работе 40%. Отказы за час: боты не просят входов")
