"""04.12 единый принцип выхода (exits.py): правила выхода — у стратегии; мозг закрывает только по закону или праву."""
import ast
from pathlib import Path

from tradebot.crypto import drills, exits

ROOT = Path(__file__).resolve().parents[1] / "tradebot" / "crypto"


def _bot_classes() -> set[str]:
    """Классы ботов (наследники strategies.Bot) — их выходы принадлежат стратегии."""
    import inspect
    from tradebot.crypto import strategies
    import importlib
    out = set()
    for f in ROOT.glob("*.py"):
        try:
            m = importlib.import_module(f"tradebot.crypto.{f.stem}")
        except Exception:  # noqa: BLE001
            continue
        for n, c in inspect.getmembers(m, inspect.isclass):
            if issubclass(c, strategies.Bot):
                out.add(n)
    return out


def _sites():
    """(модуль, класс, функция, строка) каждого close(...)/fill(...) счёта в tradebot/crypto."""
    for f in sorted(ROOT.glob("*.py")):
        t = ast.parse(f.read_text(encoding="utf-8"))
        stack = []

        def walk(n):
            push = isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            if push:
                stack.append(n)
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("close", "fill")
                    and len(n.args) >= 3):
                cls = [x.name for x in stack if isinstance(x, ast.ClassDef)]
                fn = [x.name for x in stack if not isinstance(x, ast.ClassDef)]
                yield f.stem, (cls[-1] if cls else ""), (fn[-1] if fn else ""), n.lineno
            for ch in ast.iter_child_nodes(n):
                yield from walk(ch)
            if push:
                stack.pop()
        yield from walk(t)


def test_every_exit_outside_strategy_has_owner():
    """Сторож-контракт: закрыть или урезать позицию вне кода стратегии можно только из места в exits.OWNERS
    (закон риска или явное право). Новое место выхода — строка в реестре с классом, иначе тест красный."""
    bots = _bot_classes()
    bad = []
    for mod, cls, fn, line in _sites():
        if mod in exits.SKIP_MODULES or cls in bots or (mod, fn) in exits.OWNERS:
            continue
        if mod == "arena" and cls.endswith("Bot"):
            continue
        bad.append(f"{mod}.py:{line} {cls}.{fn}")
    assert not bad, "выход вне реестра exits.OWNERS:\n" + "\n".join(bad)


def test_owner_classes_are_law_right_or_strategy():
    assert {c for c, _ in exits.OWNERS.values()} <= {exits.LAW, exits.RIGHT, exits.STRATEGY}
    assert exits.OWNERS[("pilot", "_golden")][0] == exits.LAW
    assert exits.OWNERS[("think", "_act")][0] == exits.RIGHT


def test_runtime_journal_classifies_exits(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    c = next(iter(e.bots[0].coins))
    px = e.prices[c]
    exits.STATS.clear()
    e.account.fill(e.bots[0].name, c, 100 / px, px, True, "вход")
    e.kill() if hasattr(e, "kill") and False else None
    from tradebot.crypto import pilot
    p = pilot.Pilot(None, False)
    pos = e.account.sleeves[e.bots[0].name].pos(c)
    # закрытие из места вне реестра — пишется классом unowned
    e.account.close(e.bots[0].name, c, px, "закрыл кто-то сбоку")
    assert exits.STATS.get("test", 0) + exits.STATS.get("unowned", 0) >= 1
    assert pos.qty == 0 and p is not None


def test_bot_exit_is_strategy(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    b = e.bots[0]
    c = next(iter(b.coins))
    px = e.prices[c]
    e.account.fill(b.name, c, 100 / px, px, True, "вход")
    exits.STATS.clear()
    b.close_all(e._ctx(), "правило бота")
    assert exits.STATS.get(exits.STRATEGY, 0) >= 1 and not exits.STATS.get(exits.UNOWNED)


def test_think_advice_does_not_close_position(tmp_path, monkeypatch):
    """Корень 04.12 BNB: совет ИИ «урезать» больше не режет открытую позицию — он режет следующие входы."""
    monkeypatch.delenv("THINK_EXIT", raising=False)
    from tradebot.crypto import directives, think
    e = drills._engine(tmp_path, persist=True)
    c = next(iter(e.bots[0].coins))
    px = e.prices[c]
    e.account.fill(e.bots[0].name, c, 100 / px, px, True, "вход")
    q = e.account.sleeves[e.bots[0].name].pos(c).qty
    th = think.Thinker.__new__(think.Thinker)
    th.st = {}
    monkeypatch.setattr(think, "late_trim_held", lambda *a, **k: False)
    monkeypatch.setattr(e.brain, "_range_exempt", lambda b: False)
    r = th._act(e, {"bot": e.bots[0].name, "coin": c, "qty": q}, "урезать", "шорт сильнейшей монеты")
    assert e.account.sleeves[e.bots[0].name].pos(c).qty == q
    assert "вдвое" in r
    assert any(d["kind"] == "half" and d["bot"] == e.bots[0].name for d in directives.get(e).active(e.now or 0))
