"""Живой свод правил (04.12): ворота дышат по своим теням, законы риска — никогда.
Факт сервера 04.12: тени отказов «директива Центра» +1,7% в среднем, 69% в плюс (352 сделки) — правило резало
здоровые сделки; тени «план мозга» −2,7% (555) — правило берегло деньги. Сторож класса «статичный стопор»."""
import csv
from datetime import datetime, timezone
from types import SimpleNamespace

from tradebot.crypto import rulebook


def _virt(p, rows):
    with (p / "virtual.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, ["time_utc", "bot", "coin", "side", "price", "reason", "atr_pct", "status", "result_pct", "right"])
        w.writeheader()
        for i, (why, res) in enumerate(rows):
            w.writerow({"time_utc": datetime.fromtimestamp(1_800_000_000 + i * 60, timezone.utc).isoformat(), "bot": "b",
                        "coin": "ETH", "side": "шорт", "price": 1, "reason": why, "atr_pct": 0.02, "status": "закрыта",
                        "result_pct": res, "right": ""})


def test_laws_never_breathe():
    for why in ("нет места для риска: риск бота", "дневной лимит убытка −3%", "нельзя поставить стоп: x",
                "закон Т-2: против тренда", "портфель на паузе (−3%)"):
        assert rulebook.key_of(why) == "", why


def test_gate_softens_only_when_shadows_prove_it(tmp_path):
    _virt(tmp_path, [("директива Центра Ц-159: не входить в шорт", 0.017)] * 25
          + [("директива Центра Ц-160: не входить в шорт", -0.01)] * 10
          + [("против рынка: BTC падает", 0.02)] * 14 + [("против рынка: BTC падает", -0.01)] * 20)
    st = rulebook.stats(tmp_path, 0)
    assert rulebook.judge(st["директива Центра"]) == "soft"           # 35 теней, в среднем в плюсе, 71% выигрышей
    assert rulebook.judge(st["против рынка"]) == "hard"               # в среднем плюс, но выигрышей < половины
    assert rulebook.key_of("против рынка: BTC падает") == "против рынка"   # 04.12: не закон, фильтр по данным
    assert rulebook.key_of("добор против рынка не пускаю: x") == "добор против рынка"
    assert rulebook.judge({"n": 10, "avg": 0.05, "win": 0.9}) == "hard"   # мало теней — пессимист: жёстко
    e = SimpleNamespace(cfg=SimpleNamespace(state_dir=str(tmp_path)), persist=True)
    assert rulebook.mode(e, "директива Центра Ц-1: не входить в шорт — отсев") == "soft"
    assert rulebook.mode(e, "нет места для риска: x") == ""
    assert (tmp_path / rulebook.FILE).exists() and "Живой свод" in rulebook.text(tmp_path)


def test_rulebook_off_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("RULEBOOK", "off")
    e = SimpleNamespace(cfg=SimpleNamespace(state_dir=str(tmp_path)), persist=True)
    assert rulebook.mode(e, "директива Центра Ц-1: x") == ""


def test_law_gates_never_become_soft(tmp_path):
    """Сторож иерархии: закон из owners.HARD_GATES / VAR_GATES уровня LAW не может стать мягким через свод,
    даже если все его тени в плюсе. Решает только Станислав карточкой; свод пишет довод в вечерний разбор."""
    from tradebot.crypto import owners
    laws = [k.replace("{coin}", "ETH") for k, (lvl, _, _) in owners.HARD_GATES.items() if lvl == owners.LAW]
    laws += ["конфликт: другие боты держат лонг по ETH"]
    _virt(tmp_path, [(w + " — тень", 0.03) for w in laws for _ in range(40)])
    e = SimpleNamespace(cfg=SimpleNamespace(state_dir=str(tmp_path)), persist=True)
    for w in laws:
        assert rulebook.mode(e, w) != "soft", w
    for k in rulebook.ADAPTIVE:                                    # дышащие ворота не совпадают ни с одним законом
        assert not any(k.startswith(x) or x.startswith(k) for x in laws if x.strip()), k
    rulebook._book(e)                                              # свод пересчитан (как раз в 10 мин в мозге)
    t = rulebook.text(tmp_path)
    assert "закон, жёстко" in t and "довод для карточки" in t


def test_against_market_is_data_not_law(tmp_path):
    """04.12 19:45 NY Станислав: «против рынка не входим» — наблюдение, а не закон. Фильтр живёт по теням:
    тени отказов в минусе (сервер 04.12: основной 35 теней −1,75%, 9% в плюс; арена 1767, −1,2%, 26%) — жёстко,
    тени докажут плюс — мягко сам, без карточки."""
    from tradebot.crypto import owners
    assert owners.HARD_GATES["против рынка"][0] == owners.MANDATE
    assert owners.HARD_GATES["добор против рынка"][0] == owners.MANDATE
    _virt(tmp_path, [("против рынка: BTC растёт", -0.0175)] * 32 + [("против рынка: BTC растёт", 0.01)] * 3)
    e = SimpleNamespace(cfg=SimpleNamespace(state_dir=str(tmp_path)), persist=True)
    assert rulebook.mode(e, "против рынка: BTC растёт, а заявка — шорт") == "hard"
    p2 = tmp_path / "b"; p2.mkdir()
    _virt(p2, [("против рынка: BTC растёт", 0.02)] * 25 + [("против рынка: BTC растёт", -0.01)] * 10)
    e2 = SimpleNamespace(cfg=SimpleNamespace(state_dir=str(p2)), persist=True)
    assert rulebook.mode(e2, "против рынка: BTC растёт, а заявка — шорт") == "soft"


def test_half_gate_rule8_size_shadow_and_return(tmp_path, monkeypatch):
    """Правило 8 (Станислав 04.12): пауз нет — размер ×0,5 и тень полного размера; ≥30 теней в минусе — жёстко;
    тени снова в плюсе — сами назад в ×0,5. Один механизм для всех пауз-стопоров."""
    monkeypatch.setitem(rulebook.HALF, "пауза после серии", "пауза после серии (правило 8)")
    monkeypatch.setattr(rulebook, "DATA_FIRST_MAIN", ())          # механизм HALF сам по себе (основной — по данным)
    e = SimpleNamespace(cfg=SimpleNamespace(state_dir=str(tmp_path)), persist=True)
    assert rulebook.mode(e, "пауза после серии убытков: 3 подряд") == "half"          # теней нет — ×0,5, не отказ
    assert rulebook.size_of("пауза после серии убытков (вместо паузы…)") == 0.5
    assert rulebook.size_of("директива Центра Ц-1: x") == 0.25                         # прочие — учебная ставка
    _virt(tmp_path, [("пауза после серии убытков", -0.01)] * 30)
    e.__dict__.pop("_rulebook", None)
    assert rulebook.mode(e, "пауза после серии убытков: 3 подряд") == "hard"          # тени в минусе — жёстко
    p2 = tmp_path / "up"; p2.mkdir()
    _virt(p2, [("пауза после серии убытков", -0.01)] * 10 + [("пауза после серии убытков", 0.02)] * 25)
    e2 = SimpleNamespace(cfg=SimpleNamespace(state_dir=str(p2)), persist=True)
    assert rulebook.mode(e2, "пауза после серии убытков: 3 подряд") == "half"         # снова в плюсе — назад ×0,5
    assert rulebook.mode(SimpleNamespace(cfg=None, persist=False), "пауза после серии убытков") == "half"


def test_half_gate_writes_full_size_shadow(tmp_path, monkeypatch):
    from tradebot.crypto import brain, fastmode
    monkeypatch.setitem(rulebook.HALF, "пауза после серии", "пауза после серии (правило 8)")
    monkeypatch.setattr(rulebook, "DATA_FIRST_MAIN", ())          # механизм HALF сам по себе (основной — по данным)
    monkeypatch.setattr(fastmode, "applies", lambda eng, bot: True)
    added = []
    vb = SimpleNamespace(add=lambda *a, **k: added.append(a) or True)
    e = SimpleNamespace(cfg=SimpleNamespace(state_dir=str(tmp_path)), persist=True, virtual=vb, now=1_800_000_000,
                        hist={}, loss_run={})
    soft: list = []
    assert brain._gate(e, "grid", "пауза после серии убытков: 3", soft, coin="ETH", q=-1.0, price=2000.0) is None
    assert soft and soft[0][0] == "свод: ×0,5" and len(added) == 1 and added[0][2] == "ETH"
    caps = fastmode.caps(SimpleNamespace(account=SimpleNamespace(sleeves={}), cfg=None, prices={}), "grid", "ETH",
                         1000.0, 2000.0, soft)
    assert min(caps.values()) == 500.0                                               # ×0,5, а не ×0,25


def test_series_pause_on_main_is_data_first(monkeypatch):
    """05.12 опись правил из реплик №10 («да» Станислава): на основном пауза после серии спасает (тени −1,32%) — жёстко,
    пока тени после эпохи не докажут плюс; на арене — правило 8, ×0,5."""
    from types import SimpleNamespace
    main = SimpleNamespace(cfg=SimpleNamespace(state_dir=None), persist=False)
    arena = SimpleNamespace(cfg=SimpleNamespace(state_dir=None), persist=False, arena_names=[])
    assert rulebook.mode(main, "пауза после серии убытков") == "hard"
    assert rulebook.mode(main, "серия убытков: 5 убытков подряд") == "hard"
    assert rulebook.mode(arena, "пауза после серии убытков") == "half"
    assert rulebook.mode(main, "закон С-5: ожидание") == "half"


def test_plan_side_on_main_is_half_gate():
    """05.12 расхождение аудитора и описи сведено одним владельцем: сторона плана на основном — ворота HALF."""
    from types import SimpleNamespace
    main = SimpleNamespace(cfg=SimpleNamespace(state_dir=None), persist=False)
    assert rulebook.mode(main, "план мозга: сторона — trend сейчас только шорт") == "half"
    assert rulebook.mode(main, "план мозга: SOL не в плане trend") == ""
