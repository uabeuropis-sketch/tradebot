"""Польза ИИ-критика за неделю (03.12, Станислав: «чтобы каждый доллар был с пользой»; пробная неделя GPT до 10.12).

Читает скрытые метки critic-value в комментариях PR за N дней и считает:
  • сколько потрачено (всего и на GPT), сколько PR проверено, сколько отсеяно кодом без ИИ;
  • замечания по тяжести (закон / деньги / доказательства / мелочь) — у Claude и отдельно у GPT;
  • «реальные проблемы»: серьёзные замечания (закон, деньги, доказательства) в PR, куда автор после комментария
    критика добавил коммит, — замечание повлияло на правку;
  • $ на одну реальную проблему; расхождения Claude и GPT.
Запускает Центр в вечернем итоге (нужен gh): python scripts/critic_value.py [--days 7] [--repo owner/name]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

SERIOUS = ("закон", "деньги", "доказательства")


def gh(path: str, jq: str) -> str:
    return subprocess.run(["gh", "api", path, "--jq", jq], capture_output=True, text=True, timeout=120).stdout


def collect(repo: str, days: int) -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows, page = [], 1
    while page <= 10:
        out = gh(f"repos/{repo}/issues/comments?since={since}&per_page=100&page={page}",
                 '.[] | select(.body | contains("critic-value")) | [.issue_url, .created_at, .body] | @json')
        got = [json.loads(x) for x in out.splitlines() if x.strip()]
        for url, at, body in got:
            m = re.search(r"critic-value (\{.*?\}) -->", body)
            if m:
                rows.append({"pr": int(url.rsplit("/", 1)[1]), "at": at, **json.loads(m.group(1))})
        if len(out.splitlines()) < 100:
            break
        page += 1
    return rows


def acted(repo: str, pr: int, at: str) -> bool:
    dates = gh(f"repos/{repo}/pulls/{pr}/commits?per_page=100", ".[].commit.committer.date").split()
    return any(d > at for d in dates)


def summary(rows: list[dict], act) -> dict:
    s = {"usd": 0.0, "gpt_usd": 0.0, "checked": 0, "trivial": 0, "skipped_budget": 0, "claude": {}, "gpt": {},
         "real": 0, "real_gpt": 0, "disagree": 0}
    for r in rows:
        s["usd"] += r.get("usd", 0)
        s["gpt_usd"] += r.get("gpt_usd", 0)
        k = r.get("kind")
        if k == "техправка":
            s["trivial"] += 1
            continue
        if k == "бюджет":
            s["skipped_budget"] += 1
            continue
        s["checked"] += 1
        for who, key in (("claude", "issues"), ("gpt", "gpt_issues")):
            for sev, n in (r.get(key) or {}).items():
                s[who][sev] = s[who].get(sev, 0) + n
        v = r.get("verdicts") or {}
        if "gpt" in v and v.get("gpt") != v.get("claude"):
            s["disagree"] += 1
        if act(r["pr"], r["at"]):
            s["real"] += sum(n for sev, n in (r.get("issues") or {}).items() if sev in SERIOUS)
            s["real_gpt"] += sum(n for sev, n in (r.get("gpt_issues") or {}).items() if sev in SERIOUS)
    return s


def text(s: dict, days: int) -> str:
    per = f"${s['usd'] / s['real']:.2f}" if s["real"] else "—"
    per_g = f"${s['gpt_usd'] / s['real_gpt']:.2f}" if s["real_gpt"] else "—"
    return (f"🔎 Польза ИИ-критика за {days} дн.: потрачено ${s['usd']:.2f} (из них GPT ${s['gpt_usd']:.2f}); "
            f"PR проверено {s['checked']}, отсеяно кодом {s['trivial']}, пропущено по бюджету {s['skipped_budget']}. "
            f"Замечания Claude {s['claude'] or '—'}, GPT {s['gpt'] or '—'}. Реальных проблем (автор доработал): "
            f"Claude {s['real']} ({per} за штуку), GPT {s['real_gpt']} ({per_g}); расхождений вердиктов {s['disagree']}.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--repo", default="uabeuropis-sketch/tradebot")
    a = ap.parse_args()
    s = summary(collect(a.repo, a.days), lambda pr, at: acted(a.repo, pr, at))
    print(text(s, a.days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
