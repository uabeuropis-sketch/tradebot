"""Самообновление сервера из закрытого GitHub-репозитория (с v1.6).

Зачем: Claude ведёт стратегию сам и выпускает исправления, а ставить их руками каждый раз не нужно.
Как: таймер tradebot-update.timer раз в 30 минут запускает scripts/self_update.py под пользователем bot.
  1. Забирает ветку main из репозитория (в отдельную папку ~/tradebot-src).
  2. Если там новая версия: собирает её в ~/tradebot-next и прогоняет ВСЕ тесты. Красные тесты = не ставим.
  3. Делает копию текущего кода в ~/releases/, ставит новый код (.env, state, .venv не трогает),
     перезапускает tradebot-crypto и 2 минуты проверяет, что служба жива и пишет состояние.
  4. Не ожило = автоматический откат на прошлую версию. Обо всём пишет владельцу в Telegram.
Предохранители:
  - если в .env стоит не CRYPTO_MODE=paper, автообновление само выключается (на живых деньгах
    каждое обновление только с ручным «да», пока в .env нет AUTO_UPDATE_LIVE=yes);
  - AUTO_UPDATE=off в .env полностью выключает автообновление;
  - версия, которая однажды провалила тесты или запуск, больше не ставится.
"""
from __future__ import annotations

from pathlib import Path


def read_env(env_file: Path) -> dict:
    out = {}
    if env_file.exists():
        for line in env_file.read_text(errors="replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.split(" #")[0].strip().strip('"').strip("'")
    return out


def allowed(env: dict) -> tuple[bool, str]:
    """Можно ли ставить обновления без человека."""
    if env.get("AUTO_UPDATE", "on").lower() in ("off", "no", "0", "false"):
        return False, "автообновление выключено в .env (AUTO_UPDATE=off)"
    mode = env.get("CRYPTO_MODE", "paper").lower()
    if mode != "paper" and env.get("AUTO_UPDATE_LIVE", "no").lower() != "yes":
        return False, f"режим {mode}: на живых деньгах обновления только вручную"
    if env.get("ALPACA_PAPER", "true").lower() == "false" and env.get("AUTO_UPDATE_LIVE", "no").lower() != "yes":
        return False, "Alpaca в живом режиме: обновления только вручную"
    return True, "ok"


def decide(new: str, deployed: str | None, bad: set[str]) -> str:
    """install / skip-same / skip-bad"""
    if not new:
        return "skip-same"
    if new == deployed:
        return "skip-same"
    if new in bad:
        return "skip-bad"
    return "install"


# Что живёт только на сервере и никогда не перезаписывается и не удаляется обновлением (верхний уровень папки).
KEEP = {".env", ".venv", "state", "data", "reports", ".git", ".pytest_cache"}
SKIP_ANY = {"__pycache__", ".git", ".pytest_cache"}


def sync_tree(src: Path, dst: Path) -> None:
    """Сделать код в dst таким же, как в src, не трогая KEEP. Без rsync, чтобы не зависеть от пакетов."""
    import shutil

    dst.mkdir(parents=True, exist_ok=True)
    wanted = set()
    for f in src.rglob("*"):
        rel = f.relative_to(src)
        if rel.parts[0] in KEEP or SKIP_ANY & set(rel.parts):
            continue
        wanted.add(rel)
        t = dst / rel
        if f.is_dir():
            t.mkdir(parents=True, exist_ok=True)
        else:
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, t)
    for f in sorted(dst.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        rel = f.relative_to(dst)
        if rel.parts[0] in KEEP or SKIP_ANY & set(rel.parts) or rel in wanted:
            continue
        if f.is_dir() and not f.is_symlink():
            if not any(f.iterdir()):
                f.rmdir()
        else:
            f.unlink()
