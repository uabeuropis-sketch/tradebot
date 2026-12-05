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
