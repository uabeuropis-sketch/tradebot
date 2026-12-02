"""Раз в час: выгрузить отчёты ботов в закрытый GitHub-репозиторий (см. docs/SERVER_GUIDE_RU.md, шаг 12).

Запуск вручную на сервере (под bot):  .venv/bin/python scripts/export_reports.py
Проверка без отправки:               .venv/bin/python scripts/export_reports.py --dry-run
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tradebot.crypto.config import STATE_DIR, CryptoConfig  # noqa: E402  (заодно читает .env)
from tradebot.crypto.export import build, push, service_logs, update_market  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="собрать файлы, но не отправлять")
    a = ap.parse_args()
    remote = os.getenv("REPORTS_REPO", "").strip()
    repo = Path(os.getenv("REPORTS_DIR", Path.home() / "tradebot-reports"))
    key = Path(os.getenv("REPORTS_KEY", Path.home() / ".ssh" / "reports_key"))
    if not remote and not a.dry_run:
        print("В .env нет строки REPORTS_REPO=git@github.com:ЛОГИН/РЕПО.git, выгрузка выключена.")
        return 0
    files = build(Path(STATE_DIR), repo, ROOT / ".env", log_text=service_logs())
    print("собрано:", ", ".join(files))
    if os.getenv("EXPORT_MARKET", "on").lower() not in ("off", "no", "0"):
        cfg = CryptoConfig()
        main = sorted(set(cfg.coins) | set(cfg.trend_coins))
        from tradebot.crypto.arena import ARENA_EXTRA_DEFAULT      # часовые свечи и монет арены: для тренажёра и базы монет
        extra = [c.strip().upper() for c in os.getenv("ARENA_EXTRA_COINS", ARENA_EXTRA_DEFAULT).split(",") if c.strip()]
        print(update_market(repo, main, hourly_only=[c for c in extra if c not in main]))
    try:                                   # 02.12: аудит сделок по своду законов раз в час (доля чистых входов)
        from tradebot.crypto.codex_audit import write_reports
        print(write_reports(repo / "latest", repo / "market" / "1h"))
    except Exception as ex:  # noqa: BLE001 — аудит не должен мешать выгрузке
        print(f"аудит свода не посчитан: {type(ex).__name__}: {ex}")
    if a.dry_run:
        print(f"проверка: файлы лежат в {repo}/latest, на GitHub ничего не отправлено")
        return 0
    print(push(repo, remote, key if key.exists() else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
