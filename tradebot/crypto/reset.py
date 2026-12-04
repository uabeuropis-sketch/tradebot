"""Обнуление счетов к новой точке отсчёта (04.12.2026, решение Станислава 03.12, пункт 4.12 плана исполнения).

Зачем: с 04.12 стартует новая версия модели, и её прибыль не должна смешиваться со старой. Каждый счёт —
ровно $10 000: основной крипто-счёт (бумага с учебным кошельком), демо Bybit и демо Binance Сергея (если подключён).
Арену НЕ трогаем (у неё своя папка и своя служба). Бумажный счёт Alpaca (акции) сбрасывает Станислав сам в кабинете;
боты акций сами увидят пустой счёт после перезапуска и поделят новый баланс заново (stocks/engine.split).

Как включается: строка в config/settings.env
    ACCOUNT_RESET=<метка>@<время UTC>, например 2026-12-04@2026-12-04T11:40:00Z
Разово: после выполнения рядом с состоянием остаётся reset_<метка>.json, повтор не случится.

Три шага, чтобы ничего не смешалось и не было двойных записей:
1. Старый процесс (begin): пауза основного, на биржах закрыть все позиции и снять все заявки (стопы тоже),
   записать отметку «следующий запуск — новый счёт», сохранить и выйти. systemd поднимет службу через 20 с.
2. Новый процесс до создания движка (on_start): файлы счёта переезжают в archive/reset_<метка>/ (состояние, стоп-кран,
   журнал исполнений, сверка, снимки) — движок стартует «новым счётом» с CRYPTO_PAPER_CAPITAL ($10 000), пик,
   дневной стоп и стоп-кран считаются с нуля. История сделок для обучения (trades.csv, tradedb) остаётся.
3. Новый процесс после связи с биржами (finish): баланс демо = $10 000 (Bybit — demo-apply-money). Binance
   по API баланс менять не даёт — в отметке и в Telegram будет написано, что сделать руками.
Доказательство: reset_<метка>.json и mirror_<имя>.json (equity) — оба уходят в ветку reports.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ENV = "ACCOUNT_RESET"
USD_ENV = "ACCOUNT_RESET_USD"
# файлы основного счёта, которые описывают деньги и позиции СТАРОГО счёта (а не знания модели)
FILES = ("state.json", "crane.json", "journal.csv", "recon_state.json", "pnl_snap.json", "budget.json",
         "guard.json", "guard_fills.json")


def target_usd() -> float:
    try:
        return float(os.getenv(USD_ENV, "") or os.getenv("CRYPTO_PAPER_CAPITAL", "") or 10_000)
    except ValueError:
        return 10_000.0


def parse(value: str | None) -> tuple[str, float] | None:
    """'2026-12-04@2026-12-04T11:40:00Z' → ('2026-12-04', ts). Пусто или ошибка — None (обнуления нет)."""
    if not value or "@" not in value:
        return None
    tag, when = (x.strip() for x in value.split("@", 1))
    if not tag or not all(ch.isalnum() or ch in "-_." for ch in tag):
        return None
    try:
        dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return tag, dt.timestamp()


def marker(state_dir, tag: str) -> Path:
    return Path(state_dir) / f"reset_{tag}.json"


def _read(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _write(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    tmp.replace(p)


def due(state_dir, now: float | None = None, value: str | None = None) -> str | None:
    """Метка обнуления, если его время пришло и оно ещё не начато. Иначе None."""
    got = parse(os.getenv(ENV, "") if value is None else value)
    if got is None:
        return None
    tag, ts = got
    if (time.time() if now is None else now) < ts or marker(state_dir, tag).exists():
        return None
    return tag


def pending(state_dir, value: str | None = None) -> str | None:
    """Метка обнуления, которое назначено, но ещё не начато (время могло и не прийти). Иначе None.
    04.12: письмо о выпуске ждёт обнуления, чтобы уйти с цифрами нового счёта."""
    got = parse(os.getenv(ENV, "") if value is None else value)
    if got is None or marker(state_dir, got[0]).exists():
        return None
    return got[0]


def _mirrors(eng) -> list:
    m = getattr(eng, "mirror", None)
    if m is None:
        return []
    return list(getattr(m, "mirrors", [m]))


def begin(eng, tag: str, now: float | None = None) -> str:
    """Шаг 1 (старый процесс): пауза, биржи — закрыть всё и снять заявки, отметка «следующий запуск — новый счёт»."""
    now = time.time() if now is None else now
    ex: dict = {}
    with eng.lock:
        eng.paused = "обнуление счетов"
        from .mirror import drain
        for m in _mirrors(eng):
            name = getattr(m, "name", type(m).__name__)
            r: dict = {"dropped": drain(m)}             # 04.12: неотправленные заявки старого счёта — не на биржу
            try:
                r["closed"] = m.close_all("reset") if hasattr(m, "close_all") else "не умеет"
            except Exception as e:  # noqa: BLE001 — биржа не останавливает обнуление бумаги (сверка догонит позиции)
                r["closed"] = f"ошибка: {type(e).__name__}: {e}"[:200]
            if hasattr(m, "cancel_all"):
                try:
                    r["cancelled"] = m.cancel_all()
                except Exception as e:  # noqa: BLE001
                    r["cancelled"] = f"ошибка: {type(e).__name__}: {e}"[:200]
            ex[name] = r
        try:
            eq_old = round(eng.account.equity(eng.prices), 2) if eng.prices else None
        except Exception:  # noqa: BLE001
            eq_old = None
    _write(marker(eng.cfg.state_dir, tag), {
        "tag": tag, "phase": "fresh", "t_begin": int(now), "usd": target_usd(), "main_equity_before": eq_old,
        "exchanges_close": ex})
    parts = [f"{k}: закрыто {v.get('closed')}" for k, v in ex.items()]
    return (f"🔄 Обнуление счетов ({tag}): основной был ${eq_old or 0:,.2f}. Биржи: "
            + ("; ".join(parts) if parts else "не подключены")
            + f". Перезапуск — дальше новый счёт ${target_usd():,.0f}. Арена не трогается.")


def on_start(state_dir) -> str | None:
    """Шаг 2 (новый процесс, ДО создания движка): файлы старого счёта — в архив. Текст для Telegram или None."""
    sd = Path(state_dir)
    out = None
    for p in sorted(sd.glob("reset_*.json")):
        d = _read(p)
        if not d or d.get("phase") != "fresh":
            continue
        tag = d.get("tag") or p.stem[len("reset_"):]
        arch = sd / "archive" / f"reset_{tag}"
        arch.mkdir(parents=True, exist_ok=True)
        moved = []
        for f in FILES:
            src = sd / f
            if src.exists():
                shutil.move(str(src), str(arch / f))
                moved.append(f)
        d.update(phase="done", t_done=int(time.time()), archive=str(arch), moved=moved, balance="ждёт связи с биржами")
        _write(p, d)
        out = (f"🆕 Обнуление {tag}: старый счёт в архиве ({len(moved)} файлов), основной стартует с "
               f"${float(d.get('usd') or target_usd()):,.0f}, пик, дневной стоп и стоп-кран — с нуля. "
               "История сделок для обучения сохранена. Арена не тронута.")
    return out


def finish(eng, wait_s: float = 600, step_s: float = 5) -> dict:
    """Шаг 3 (новый процесс, фоном): баланс демо-счетов = цель. Пишет итог в отметку. Возвращает {счёт: итог}."""
    sd = Path(eng.cfg.state_dir)
    todo = [(p, d) for p in sorted(sd.glob("reset_*.json"))
            if (d := _read(p)) and d.get("phase") == "done" and not d.get("balance_done")]
    if not todo:
        return {}
    usd = float(todo[-1][1].get("usd") or target_usd())
    res: dict = {}
    t_end = time.time() + wait_s
    for m in _mirrors(eng):
        name = getattr(m, "name", type(m).__name__)
        while getattr(m, "base", True) is None and time.time() < t_end:
            time.sleep(step_s)                       # связь с биржей ещё не поднялась
        if getattr(m, "base", True) is None:
            res[name] = "нет связи с биржей — баланс не выставлен, повтор при следующем запуске"
            continue
        if not hasattr(m, "set_balance"):
            res[name] = (f"баланс демо по API не меняется — выставить ${usd:,.0f} вручную в кабинете демо-счёта"
                         if name == "binance" else "баланс не меняется (не демо-счёт с виртуальными деньгами)")
            continue
        try:
            res[name] = m.set_balance(usd)
            if hasattr(m, "_refresh_equity"):
                m._refresh_equity(force=True)
            if hasattr(m, "rebase_tracking"):        # сверка с бумагой — с новой отправной точки
                m.rebase_tracking("обнуление " + str(usd))
            if hasattr(m, "_save"):
                m._save()
        except Exception as e:  # noqa: BLE001
            res[name] = f"ошибка: {type(e).__name__}: {e}"[:200]
    ok = all(not str(v).startswith(("ошибка", "нет связи")) for v in res.values())
    for p, d in todo:
        d.update(balance=res or "биржи не подключены", balance_done=ok, t_balance=int(time.time()))
        _write(p, d)
    return res


def finish_async(eng, notify=None) -> None:
    """finish() фоном; итог — в Telegram через notify(text)."""
    def run():
        try:
            res = finish(eng)
        except Exception as e:  # noqa: BLE001
            res = {"ошибка": f"{type(e).__name__}: {e}"}
        if res and notify:
            try:
                notify("🔄 Обнуление, балансы бирж: " + "; ".join(f"{k}: {v}" for k, v in res.items()))
            except Exception:  # noqa: BLE001
                pass
    threading.Thread(target=run, name="account-reset", daemon=True).start()
