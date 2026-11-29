"""Настройки из репозитория: config/settings.env (с v1.16, 29.11.2026).

Зачем: несекретные настройки (Id чатов, лимиты, расписания, включение ботов, плечо на бумаге) Claude меняет
коммитом в main, сервер берёт их при самообновлении сам и перезапускает ботов. Руками в .env ничего не вписывать.

Порядок (кто главнее): значение по умолчанию в коде < .env на сервере < config/settings.env из репозитория.
Исключения, которые живут ТОЛЬКО в .env на сервере и из репозитория не меняются никогда:
- секреты: всё, где в имени KEY, SECRET, TOKEN, PASSWORD, PRIVATE (ключи API, токен бота);
- предохранители денег и доступа (PROTECTED): режим paper/live, подтверждение живой торговли, автообновление,
  Id владельца, адрес репозитория.
Если .env говорит «живые деньги» (CRYPTO_MODE не paper или ALPACA_PAPER=false), файл из репозитория не
применяется вообще: на живых деньгах любое изменение только по «да» владельца.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "config" / "settings.env"

SECRET_RE = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE|CREDENTIAL)", re.I)
PROTECTED = {
    "CRYPTO_MODE", "ALPACA_PAPER", "LIVE_TRADING_CONFIRMED",          # деньги
    "AUTO_UPDATE", "AUTO_UPDATE_LIVE",                                 # кто ставит обновления
    "TELEGRAM_ALLOWED_CHAT_ID",                                        # кто владелец пульта
    "REPORTS_REPO", "REPORTS_DIR", "CRYPTO_STATE_DIR",                 # куда пишем и откуда берём код
    "REPO_SETTINGS",                                                   # выключатель этого механизма
}
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

_applied: dict[str, str] = {}     # что применили из репозитория (для /settings и отчёта)
_skipped: dict[str, str] = {}     # что отбросили и почему
_done = False


def is_secret(key: str) -> bool:
    return bool(SECRET_RE.search(key))


def allowed_key(key: str) -> tuple[bool, str]:
    if not KEY_RE.match(key):
        return False, "имя не в формате ЗАГЛАВНЫЕ_БУКВЫ"
    if is_secret(key):
        return False, "секрет: только в .env на сервере"
    if key in PROTECTED:
        return False, "предохранитель: только в .env на сервере"
    return True, "ok"


def parse(text: str) -> list[tuple[int, str, str]]:
    """Строки KEY=VALUE → [(номер строки, KEY, VALUE)]. Комментарии # и пустые строки пропускаются."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" not in s:
            out.append((n, s, None))      # битая строка — поймает тест
            continue
        k, v = s.split("=", 1)
        v = v.split(" #")[0].strip().strip('"').strip("'")
        out.append((n, k.strip(), v))
    return out


def read_env_file(path: Path) -> dict:
    out = {}
    if path.exists():
        for _, k, v in parse(path.read_text(errors="replace")):
            if v is not None:
                out[k] = v
    return out


def live_money(env: dict) -> bool:
    mode = (env.get("CRYPTO_MODE") or os.environ.get("CRYPTO_MODE") or "paper").lower()
    paper = (env.get("ALPACA_PAPER") or os.environ.get("ALPACA_PAPER") or "true").lower()
    return mode != "paper" or paper in ("false", "0", "no")


def apply(file: Path | None = None, env_file: Path | None = None, force: bool = False) -> dict[str, str]:
    """Положить настройки из репозитория в os.environ (поверх .env). Повторный вызов ничего не делает."""
    global _done
    if _done and not force:
        return dict(_applied)
    _done = True
    _applied.clear()
    _skipped.clear()
    if os.environ.get("REPO_SETTINGS", "on").lower() in ("off", "no", "0"):
        return {}
    file = file or FILE
    env = read_env_file(env_file or ROOT / ".env")
    if not file.exists():
        return {}
    if live_money(env):
        _skipped["*"] = "живые деньги в .env: настройки из репозитория не применяются"
        print("settings.env: живые деньги, настройки из репозитория не применяются", flush=True)
        return {}
    for _, k, v in parse(file.read_text(errors="replace")):
        if v is None:
            continue
        ok, why = allowed_key(k)
        if not ok:
            _skipped[k] = why
            continue
        os.environ[k] = v
        _applied[k] = v
    return dict(_applied)


def applied() -> dict[str, str]:
    return dict(_applied)


def skipped() -> dict[str, str]:
    return dict(_skipped)


def describe(env_file: Path | None = None) -> str:
    """Текст для /settings и для отчёта: что откуда взято. Значения секретов не показываются никогда."""
    env = read_env_file(env_file or ROOT / ".env")
    lines = ["⚙️ Настройки", "", "Из репозитория (config/settings.env, меняет Claude):"]
    lines += [f"  {k} = {v}" for k, v in sorted(_applied.items())] or ["  (ничего)"]
    local = {k: v for k, v in env.items() if k not in _applied}
    lines += ["", "Только на сервере (.env):"]
    for k in sorted(local):
        shown = "задан, скрыт" if is_secret(k) else (local[k] or "(пусто)")
        if is_secret(k) and not local[k]:
            shown = "НЕ ЗАДАН"
        lines.append(f"  {k} = {shown}")
    if not local:
        lines.append("  (файла .env нет)")
    shadow = sorted(k for k in env if k in _applied and env[k] != _applied[k])
    if shadow:
        lines += ["", "В .env устарело (действует значение из репозитория): " + ", ".join(shadow)]
    if _skipped:
        lines += ["", "Не применено: " + "; ".join(f"{k} ({w})" for k, w in sorted(_skipped.items()))]
    return "\n".join(lines)
