"""Ежечасная сверка счёта независимым пересчётом (01.12.2026, регламент Mercury по образцу фондов, Д-57).

В фонде и у маркет-мейкера каждый час позиции и деньги своей системы сверяются с биржей и брокером: расхождение —
инцидент высшего уровня. У нас пока бумага, биржи нет, поэтому сверяем счёт движка с независимым источником —
журналом исполнений journal.csv (каждая заявка пишется туда в момент исполнения, отдельно от состояния счёта):
  * позиция по каждому боту и монете = сумма исполнений по журналу;
  * комиссии и реализованный результат = суммы по журналу.
Старые расхождения (до запуска сверки) не наказываем: при первом запуске запоминается разница «счёт − журнал»,
дальше любая НОВАЯ разница — тревога С1 («сверка не сходится») и красная строка в /promises.
Капсулы с виртуальной книгой (carry, basis) зачисляют фандинг и базис напрямую — их деньги не сверяем, только позиции.
Журнал читается с места прошлой сверки (не целиком). До живых денег это заменится сверкой с биржей.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

TOL_DUST_USD = 0.01     # расхождение позиции дешевле цента — округление журнала, не ошибка
TOL_QTY = 1e-6          # относительная точность: журнал пишет 8 значащих цифр
TOL_USD = 0.25          # 04.12 Т-652: $0.05 ловил копеечное округление журнала по 5 ботам арены сразу (С1 зря);
#                         потерянное исполнение видно по позиции (TOL_QTY), а не по центам реализованного
# 02.12 В-16: в журнале арены остались двойные строки закрытий pyramid / pyramid_trail (BTC 23:59 и 00:01, ETH и SOL
# 00:09 и 00:38) от перезапусков до исправления #140/#153 — счёт верный, журнал с лишними строками. Новая метка базы
# один раз принимает эту историю за старое расхождение; дальше сверка снова ловит любую НОВУЮ разницу.
# 03.12 Т-446/Т-454/Т-458: в журнале основного лишние строки «защита: пробой коридора — половина позиции» grid
# BNB/PEPE/SUI 06:10 и 08:09 UTC — повторный срез после перезапуска, когда счёт откатился к сохранению, а журнал
# остался (сторона пробоя жила в памяти, исправлено Т-403; цикл, стоявший 16 мин 12:09, убит SIGKILL — исправлено
# PR #266). Счёт верный (по нему ведётся зеркало Bybit со стопами), журнал с фантомными строками: новая база.
# 05.12 Т-904: ladder_kb −$0.35 и grid_a5 +$0.28 — не потерянная сделка, а округление итога в журнале до цента: у
# лесенки и сетки итог сделки почти постоянный, ошибка округления копилась в одну сторону (620 сделок ladder_kb: журнал
# выше счёта на $0.52; 250 сделок grid_a5: ниже на $0.38). С 05.12 журнал пишет итог с точностью 1e-6 (paper._log);
# накопленное до правки — старое расхождение, новая база.
REBASE = "2026-12-05-journal-cents"
VIRTUAL = ("carry", "basis")


class Recon:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.st = self._load()
        if self.st.get("rebase") != REBASE:       # разовая новая база (см. REBASE)
            self.st.update(base=None, alerted="", rebase=REBASE)

    def _load(self) -> dict:
        try:
            return json.loads((self.folder / "recon_state.json").read_text())
        except (OSError, ValueError):
            return {"offset": 0, "qty": {}, "fees": {}, "pnl": {}, "base": None, "alerted": ""}

    def _save(self) -> None:
        (self.folder / "recon_state.json").write_text(json.dumps(self.st, ensure_ascii=False))

    def _read_journal(self) -> None:
        p = self.folder / "journal.csv"
        if not p.exists():
            return
        size = p.stat().st_size
        if size < self.st["offset"]:          # журнал заменили — читаем заново, база заново
            self.st.update(offset=0, qty={}, fees={}, pnl={}, base=None)
        with p.open(newline="") as f:
            f.seek(self.st["offset"])
            head = None
            if self.st["offset"] == 0:
                head = next(csv.reader([f.readline()]))
            else:
                head = ["time_utc", "bot", "coin", "side", "qty", "price", "notional", "fee", "realized_pnl", "reason"]
            while True:
                line = f.readline()
                if not line:
                    break
                if not line.endswith("\n"):   # строка ещё дописывается — дочитаем в следующий раз
                    f.seek(f.tell() - len(line.encode()))
                    break
                try:
                    r = dict(zip(head, next(csv.reader([line]))))
                    q = float(r["qty"]) * (1 if r["side"] == "buy" else -1)
                    fee, pnl = float(r["fee"]), float(r["realized_pnl"])
                except (KeyError, ValueError, StopIteration):
                    continue
                k = f"{r['bot']}|{r['coin']}"
                self.st["qty"][k] = self.st["qty"].get(k, 0.0) + q
                try:                          # 04.12 В10: последняя цена монеты из журнала — для оценки пыли
                    self.st.setdefault("px", {})[r["coin"]] = float(r.get("price") or 0) or self.st.get("px", {}).get(r["coin"], 0.0)
                except ValueError:
                    pass
                self.st["fees"][r["bot"]] = self.st["fees"].get(r["bot"], 0.0) + fee
                self.st["pnl"][r["bot"]] = self.st["pnl"].get(r["bot"], 0.0) + pnl
            self.st["offset"] = f.tell()

    def _diff(self, eng) -> dict:
        d = {}
        for b, s in eng.account.sleeves.items():
            for c in set(s.positions) | {k.split("|")[1] for k in self.st["qty"] if k.startswith(b + "|")}:
                d[f"q|{b}|{c}"] = s.pos(c).qty - self.st["qty"].get(f"{b}|{c}", 0.0)
            if b.split("_")[0] not in VIRTUAL:
                d[f"f|{b}"] = s.fees - self.st["fees"].get(b, 0.0)
                d[f"p|{b}"] = s.realized - self.st["pnl"].get(b, 0.0)
        return d

    def run(self, eng, now: float) -> tuple[dict, list[str]]:
        self._read_journal()
        diff = self._diff(eng)
        if self.st["base"] is None:
            self.st["base"] = diff
        base = self.st["base"]
        # 04.12 Т-679: ladder_cap сняли с арены 02.12 (#153) с открытыми позициями — рукав пропал из состояния без строк
        # закрытия, а 04.12 (#349) вернули с чистым счётом. Журнал помнил старые позиции и комиссии — сверка красная.
        # Бот, которого сверка раньше не видела (новый или снова на арене после снятия), начинает с базы: его прошлое
        # в журнале — не расхождение. Дальше любая НОВАЯ разница по нему ловится как обычно.
        now_bots = sorted(eng.account.sleeves)
        known = set(self.st.get("bots") or {k.split("|")[1] for k in base})
        for k, v in diff.items():
            if k.split("|")[1] not in known:
                base[k] = v
        self.st["bots"] = now_bots
        bad = []
        for k, v in diff.items():
            dv = v - base.get(k, 0.0)
            if k.startswith("q|"):
                b, c = k.split("|")[1:]
                ref = max(abs(eng.account.sleeves[b].pos(c).qty), 1e-9)
                px = (getattr(eng, "prices", None) or {}).get(c) or (self.st.get("px") or {}).get(c) or 0.0
                # 04.12 В10 (чекап 05:30 NY): монеты охотников (GRASS) после закрытия выпадают из цен движка — px=0, и
                # пыль 3,5e-06 штуки красила сверку 5+ ч. Цена берётся из последней строки журнала по этой монете.
                # 02.12: после закрытия позиции счёт = 0, а журнал хранит 8 значащих цифр — остаток-пыль ($0.000002
                # по BNB) красил сверку в красный. Пыль дешевле цента — не расхождение.
                # Цены нет нигде (монету закрыли до этой правки — журнал уже прочитан): закрытая позиция и остаток
                # меньше 1e-4 штуки — тоже пыль.
                closed_dust = not px and eng.account.sleeves[b].pos(c).qty == 0 and abs(dv) < 1e-4
                if abs(dv) > max(TOL_QTY * ref, 1e-9) and not (px and abs(dv) * px < TOL_DUST_USD) and not closed_dust:
                    bad.append(f"{b} {c}: позиция по счёту и по журналу расходится на {dv:+.6g}")
            elif abs(dv) > TOL_USD:
                b = k.split("|")[1]
                bad.append(f"{b}: {'комиссии' if k[0] == 'f' else 'реализовано'} расходятся на ${dv:+,.2f}")
        res = {"t": now, "ok": not bad, "checked": len(diff),
               "detail": "счёт сходится с журналом исполнений" if not bad else "; ".join(bad[:5])}
        (self.folder / "recon.json").write_text(json.dumps(res, ensure_ascii=False))
        ev = []
        key = "|".join(bad[:5])
        if bad and key != self.st.get("alerted"):
            book = "🏟 " if hasattr(eng, "arena_names") else ""
            ev.append(f"{book}🛡 Риск-офис · сверка не сходится: " + "; ".join(bad[:5]))
        self.st["alerted"] = key
        self._save()
        return res, ev
