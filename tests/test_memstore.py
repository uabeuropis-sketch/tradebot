"""Сторож класса «перезапуск ломает состояние» (04.12): память движка либо переживает перезапуск, либо явно кэш."""
import re
from pathlib import Path

from tradebot.crypto import memstore

SRC = Path(__file__).resolve().parents[1] / "tradebot" / "crypto"
# поля, которые модули заводят на движке: eng/e/self движка .__dict__.setdefault("имя", …)
PAT = re.compile(r"\b(?:eng|e|self)\.__dict__\.setdefault\(\"([A-Za-z_]+)\"")
# объекты, у которых self — не движок (своё состояние и свой срок жизни)
NOT_ENGINE = {"brain.py", "arena.py", "kbbots.py", "drills.py"}


def _engine_fields():
    out = {}
    for f in SRC.glob("*.py"):
        txt = f.read_text(encoding="utf-8")
        for m in PAT.finditer(txt):
            line = txt[txt.rfind("\n", 0, m.start()) + 1: m.start()]
            if f.name in NOT_ENGINE and "self.__dict__" in m.group(0):
                continue
            if "b.__dict__" in line:
                continue
            out.setdefault(m.group(1), f.name)
    return out


def test_every_engine_memory_field_has_a_decision():
    """Новое поле памяти движка без решения «сохранять / кэш» — красный тест: после перезапуска закон забудет."""
    known = set(memstore.PERSIST) | set(memstore.EPHEMERAL)
    missing = {k: f for k, f in _engine_fields().items() if k not in known}
    assert not missing, f"поля памяти движка без решения в memstore.PERSIST/EPHEMERAL: {missing}"


def test_persist_roundtrip_through_json():
    import json

    class E:
        pass
    e = E()
    e.loss_run = {"grid": 4}
    e.codex_cool = {("grid", "ETH", -1): 1796400000.0}
    e.codex_day = {"grid": ("2026-12-04", -12.5)}
    e._trail_best = {("trend", "BTC"): (1, 50000.0, 51000.0)}
    e._dial_lent = {"grid": 12.0}
    d = json.loads(json.dumps(memstore.dump(e)))
    f = E()
    memstore.restore(f, d)
    assert f.loss_run == {"grid": 4}
    assert f.codex_cool[("grid", "ETH", -1)] == 1796400000.0
    day, v = f.codex_day["grid"]
    assert day == "2026-12-04" and v == -12.5
    assert f._trail_best[("trend", "BTC")][1] == 50000.0


def test_engine_save_load_keeps_law_memory(tmp_path):
    """Серия убытков и «не отыгрываться» переживают перезапуск движка."""
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    cfg = CryptoConfig(state_dir=tmp_path)
    e = Engine(cfg)
    e.loss_run = {"grid": 4}
    e.codex_cool = {("grid", "ETH", -1): 1796400000.0}
    e.save()
    e2 = Engine(cfg)
    assert e2.load()
    assert e2.loss_run == {"grid": 4} and ("grid", "ETH", -1) in e2.codex_cool


BRAIN_PAT = re.compile(r"self\.__dict__\.setdefault\(\"([A-Za-z_]+)\"|getattr\(self, \"(_?[A-Za-z_]+)\", (?:False|None|0|\{\})\)")


def test_every_brain_memory_field_has_a_decision():
    """Память мозга: каждое поле, заведённое на ходу (setdefault / getattr с умолчанием), — сохранять или кэш."""
    txt = (SRC / "brain.py").read_text(encoding="utf-8")
    fields = {a or b for a, b in BRAIN_PAT.findall(txt)}
    known = set(memstore.BRAIN_PERSIST) | set(memstore.BRAIN_EPHEMERAL)
    import tradebot.crypto.brain as br
    methods = {n for n in dir(br.Brain)}
    missing = sorted(f for f in fields if f not in known and f not in methods)
    assert not missing, f"поля памяти мозга без решения в memstore.BRAIN_PERSIST/BRAIN_EPHEMERAL: {missing}"


def test_brain_memory_survives_restart(tmp_path):
    """Лимит открытий в час, гистерезис Р-17, перекрытие серии и счётчики дня переживают перезапуск."""
    from collections import Counter, deque
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    cfg = CryptoConfig(state_dir=tmp_path)
    e = Engine(cfg)
    b = e.brain
    b.opens = {"grid": deque([100.0, 200.0])}
    b._scen_half = True
    b.streak_block = {"grid": 1796400000.0}
    b.day = Counter({"отклонено": 7})
    b.starve = {"grid": {499000: [3, 2, Counter({"нет места": 2})]}}
    b.trail = {"grid": deque([(1.0, True, "нет места")], maxlen=200)}
    e.save()
    e2 = Engine(cfg)
    assert e2.load()
    b2 = e2.brain
    assert list(b2.opens["grid"]) == [100.0, 200.0] and isinstance(b2.opens["grid"], deque)
    assert b2._scen_half is True and b2.streak_block["grid"] == 1796400000.0
    assert b2.day["отклонено"] == 7
    b2.starve["grid"][499000][2]["нет места"] += 1
    assert b2.starve["grid"][499000][2]["нет места"] == 3
    assert b2.trail["grid"].maxlen == 200 and b2.trail["grid"][0] == (1.0, True, "нет места")


def test_new_sleeve_after_save_gets_no_money_from_air(tmp_path, monkeypatch):
    """05.12 №666: рукав, которого не было в сохранении, приходит с нулём; лишний капитал из воздуха снимается."""
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    from tradebot.crypto.paper import Sleeve
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    cfg = CryptoConfig(state_dir=tmp_path)
    e = Engine(cfg)
    base = sum(s.capital for s in e.account.sleeves.values())
    assert abs(base - cfg.paper_capital) < 1
    e.save()
    e2 = Engine(cfg)
    e2.account.sleeves["new_sleeve_x"] = Sleeve(864.0)          # новый рукав в целевых долях после выката
    assert e2.load()
    assert e2.account.sleeves["new_sleeve_x"].capital == 0.0
    assert abs(sum(s.capital for s in e2.account.sleeves.values()) - cfg.paper_capital) < 1
    # уже сохранённое состояние с лишними деньгами (до правки) чинится при загрузке, пик — на ту же сумму
    e2.account.sleeves["grid"].capital += 684.0
    e2.peak = cfg.paper_capital + 1288.0
    e2.save()
    e3 = Engine(cfg)
    assert e3.load()
    assert abs(sum(s.capital for s in e3.account.sleeves.values()) - cfg.paper_capital) < 1
    assert abs(e3.peak - (cfg.paper_capital + 604.0)) < 1
