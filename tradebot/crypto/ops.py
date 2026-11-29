"""Простые действия с сервером из Telegram (с v1.16): версия, проверить обновление, перезапуск, настройки.

Только для владельца. Всё, что требует root, идёт через узкие правила sudoers (deploy/sudoers-tradebot):
перезапуск службы ботов и запуск самообновления. Секреты в ответах не показываются никогда.
"""
from __future__ import annotations

import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .. import repo_settings

HOME = Path.home()
MARK, BAD, SRC = HOME / ".tradebot_deployed", HOME / ".tradebot_bad", HOME / "tradebot-src"
SERVICE = "tradebot-crypto"
OWNER_OPS = {"/version", "/update", "/restart", "/settings"}

OPS_HELP = """Сервер (решения — Центр принятия решений):
/version — какая версия стоит, когда проверялось обновление
/update — проверить и поставить обновление из GitHub сейчас (тесты + откат, как обычно)
/restart — перезапустить ботов (счёт и позиции сохраняются)
/settings — какие настройки действуют и откуда (ключи не показываются)"""


def run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def version_text() -> str:
    deployed = MARK.read_text().strip() if MARK.exists() else ""
    lines = ["🧩 Версия ботов"]
    if not deployed:
        lines.append("Самообновление ещё ни разу не ставило версию (поставлено вручную).")
    else:
        msg = ""
        try:
            r = run(["git", "-C", str(SRC), "log", "-1", "--format=%s", deployed])
            msg = r.stdout.strip()
        except Exception:  # noqa: BLE001
            pass
        when = datetime.fromtimestamp(MARK.stat().st_mtime, timezone.utc).strftime("%d.%m %H:%M UTC")
        lines.append(f"Стоит {deployed[:8]} (с {when})" + (f": {msg}" if msg else ""))
    try:
        latest = run(["git", "-C", str(SRC), "rev-parse", "HEAD"]).stdout.strip()
        if latest and deployed and latest != deployed:
            bad = BAD.read_text().split() if BAD.exists() else []
            lines.append(f"В GitHub есть {latest[:8]}" + (" — отклонена (тесты или запуск не прошли)" if latest in bad
                                                          else " — поставится при следующей проверке"))
    except Exception:  # noqa: BLE001
        pass
    lines.append("Проверка обновлений идёт сама каждые 10 минут. Сейчас: /update")
    return "\n".join(lines)


def request_update() -> str:
    try:
        r = run(["sudo", "-n", "/usr/bin/systemctl", "start", "--no-block", "tradebot-update.service"])
    except Exception as e:  # noqa: BLE001
        return f"Не смог запустить проверку обновления: {type(e).__name__}"
    if r.returncode != 0:
        return ("Не смог запустить проверку обновления: нет разрешения. Нужен один раз tradebot-setup на сервере "
                "(docs/SERVER_GUIDE_RU.md, шаг 15). Обновление всё равно поставится само в течение 10–30 минут.")
    return "🔎 Проверяю обновление. Если есть новая версия: тесты → установка → перезапуск, итог придёт сюда."


def restart_later(eng=None, delay: float = 3.0) -> str:
    """Перезапуск через systemd (тот же, что делает самообновление). Сначала сохраняем состояние."""
    def go():
        time.sleep(delay)              # ответ «перезапускаю» успевает уйти в Telegram
        try:
            if eng is not None and getattr(eng, "persist", False):
                with eng.lock:
                    eng.save()
        except Exception as e:  # noqa: BLE001
            print(f"save before restart failed: {type(e).__name__}", flush=True)
        r = run(["sudo", "-n", "/usr/bin/systemctl", "restart", SERVICE], timeout=120)
        if r.returncode != 0:
            print("restart from telegram failed:", r.stderr.strip()[-200:], flush=True)
    threading.Thread(target=go, daemon=True).start()
    return "🔁 Перезапускаю ботов. Через минуту придёт «Крипто-боты запущены (продолжение)»."


def settings_text() -> str:
    return repo_settings.describe()


def handle(cmd: str, eng=None) -> str | None:
    if cmd == "/version":
        return version_text()
    if cmd == "/update":
        return request_update()
    if cmd == "/restart":
        return restart_later(eng)
    if cmd == "/settings":
        return settings_text()
    return None
