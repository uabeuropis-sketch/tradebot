"""Защита от повтора: паузы торговли по часам и суткам недопустимы (Станислав 03.12 и 04.12).

04.12 чекап нашёл паузы после стопа, зашитые в самих стратегиях (сетка и лесенка 48 ч, охотники 2 ч, фандинг 24 ч,
опционы 12 ч, боты арены 12–24 ч). Этот тест падает, если такая пауза появится снова. Новое исключение — только
строкой в ALLOW с причиной (законы риска или «один вход на сигнал»), и его называют Станиславу.
"""
from __future__ import annotations

import re
from pathlib import Path

from tradebot import repo_settings
from tradebot.crypto import hunt, hunt_wallet, pauses
from tradebot.crypto.strategies import GridBot, LadderBot
from tradebot.options import brain as opt_brain

ROOT = Path(__file__).resolve().parents[1]
# 04.12 единая модель: время бывает не только «now», но и «bar.t»/«ts» (так 4-часовая пауза хеджа прошла мимо сторожа)
PAT = re.compile(r"(cool|pause|block|ban|until)[^=\n]*=[^\n]*(now|\bbar\.t\b|\bts\b|\bt\b)[^\n]*\+[^\n]*\*\s*(3600|86400)")
# файл → фрагмент строки → почему это не пауза торговли
ALLOW = {
    ("tradebot/crypto/oversight.py", "COOLDOWN_H * 3600"): "настройка, на сервере 1 мин (OVERSIGHT_COOLDOWN_H)",
    ("tradebot/crypto/oversight.py", "SIDE_BAN_H * 3600"): "настройка, на сервере 1 мин (OVERSIGHT_SIDE_BAN_H)",
    ("tradebot/crypto/oversight.py", "now + h * 3600"): "ручная команда Центра !cooldown",
    ("tradebot/crypto/arena.py", "ctx.now + 3 * 3600"): "один вход на сигнал пролива (после входа, не после стопа)",
    ("tradebot/crypto/arena.py", "ctx.now + 4 * 3600"): "один вход на край коридора (после входа, не после стопа)",
    ("tradebot/crypto/strategies.py", "brake_until"): "тормоз доборов в импульс против позиции (вход не запрещён)",
    ("tradebot/crypto/crane.py", "COOL_D * 86400"): "закон стоп-крана капсулы −7,5% (законы риска — только по «да»)",
    ("tradebot/crypto/pods.py", "POD_COOL_D * 86400"): "стоп капсулы −7,5% → выключить (закон риска, только по «да»)",
    ("tradebot/crypto/engine.py", "self.now + 24 * 3600"): "АВАРИЯ: монета −20% за час (защита от обвала как OM, закон)",
    ("tradebot/crypto/pilot.py", "GOLD_PAUSE_H * 3600"): "настройка, на сервере 1 мин (GOLDEN_PAUSE_H)",
    ("tradebot/crypto/toolkit.py", "SCHOOL_DD_PAUSE_H"): "настройка, на сервере 1 мин (SCHOOL_DD_PAUSE_H)",
    ("tradebot/crypto/carrydesk.py", "now + 7 * 86400"): "стоп-кран капсулы кэрри −7,5% (закон риска, только по «да»)",
    ("tradebot/crypto/arena.py", "until=bar.t + int(self.hold * 3600)"): "срок удержания позиции страховщика (стоп по времени, не пауза)",
    ("tradebot/crypto/regime_desk.py", "self.t + 24 * 3600"): "верхняя граница режима «шок»; кончается раньше по условию (рынок успокоился)",
}


def test_after_stop_never_longer_than_minute(monkeypatch):
    monkeypatch.setenv("AFTER_STOP_S", str(48 * 3600))
    assert pauses.after_stop_s() <= 60
    monkeypatch.delenv("AFTER_STOP_S")
    assert pauses.after_stop_s() <= 60


def test_strategy_pauses_after_stop_le_minute():
    assert GridBot(["BTC"]).cool <= 60
    assert LadderBot(["BTC"]).cool <= 60
    assert GridBot(["BTC"], cooldown_h=48).cool <= 60       # старый вызов с 48 ч тоже не даёт паузу
    assert hunt.COOL_S <= 60 and hunt_wallet.COOL_S <= 60 and opt_brain.COOL_S <= 60


def test_server_pause_settings_le_minute():
    conf = {k: v for _, k, v in repo_settings.parse((ROOT / "config/settings.env").read_text(encoding="utf-8")) if v}
    for k in ("GOLDEN_PAUSE_H", "OVERSIGHT_COOLDOWN_H", "OVERSIGHT_SIDE_BAN_H", "SCHOOL_DD_PAUSE_H", "BRAIN_AUTOPAUSE_H"):
        assert float(conf[k]) <= 0.0167, k
    assert float(conf["CODEX_REVENGE_MIN"]) <= 1


def test_no_new_hour_pauses_in_trading_code():
    bad = []
    for p in sorted((ROOT / "tradebot").rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if PAT.search(line) and not any(f == rel and frag in line for f, frag in ALLOW):
                bad.append(f"{rel}:{i}: {line.strip()}")
    assert not bad, "пауза торговли по часам/суткам (недопустимо, см. tradebot/crypto/pauses.py):\n" + "\n".join(bad)


def test_guard_every_bot_pause_has_owner_and_condition():
    """04.12 карта конфликтов №8: каждая запись eng.bot_paused[...] = «причина» начинается с ключа реестра
    pauses.BOT_PAUSE_LIFT — у паузы есть владелец и условие снятия. Новая пауза без строки в реестре — красный тест."""
    import re
    keys = tuple(pauses.BOT_PAUSE_LIFT)
    pat = re.compile(r"bot_paused\[[^]]+\]\s*=\s*(.+)$")
    bad = []
    for p in sorted((ROOT / "tradebot").rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        if rel.endswith("drills.py"):
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            m = pat.search(line)
            if not m:
                continue
            rhs = m.group(1).strip()
            lit = re.match(r'f?"([^"{]*)', rhs)
            text = lit.group(1) if lit else ""
            if rel.endswith("brainproc.py") and rhs.startswith("why"):
                text = "retire:"                       # причина приходит из рамки совета !retire
            if not any(text.startswith(k) or (k.startswith("за ") and k in rhs) for k in keys):
                bad.append(f"{rel}:{i}: {line.strip()}")
    assert not bad, "пауза бота без владельца и условия снятия (pauses.BOT_PAUSE_LIFT):\n" + "\n".join(bad)
