"""Самообновление из GitHub с тестами и откатом. Подробно: tradebot/selfupdate.py, docs/SERVER_GUIDE_RU.md шаг 12.

Вручную на сервере (под bot):  .venv/bin/python scripts/self_update.py
Только посмотреть, что будет:   .venv/bin/python scripts/self_update.py --dry-run
"""
from __future__ import annotations

import argparse

import shutil
import subprocess
import sys
import time
from pathlib import Path

LIVE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIVE))

from tradebot.crypto.export import git_env, scrub, env_secrets  # noqa: E402
from tradebot.selfupdate import allowed, decide, read_env, sync_tree  # noqa: E402

HOME = Path.home()
SRC, NEXT, RELEASES = HOME / "tradebot-src", HOME / "tradebot-next", HOME / "releases"
MARK, BAD = HOME / ".tradebot_deployed", HOME / ".tradebot_bad"
ULOG = HOME / ".tradebot_update_log"          # последние попытки обновления с хвостом ошибок — уходит в отчёты (01.12)
KEY = HOME / ".ssh" / "reports_key"
PY = LIVE / ".venv" / "bin" / "python"
SERVICE = "tradebot-crypto"


def run(cmd, cwd=None, env=None, timeout=900):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def update_chat(env: dict) -> str:
    """Куда писать об обновлениях: в общую группу, если она есть, иначе владельцу (как пульт, v1.12)."""
    try:                                          # группа стала супергруппой: номер запомнил пульт
        moved = (LIVE / "state" / "crypto" / "group_id.txt").read_text().strip()
    except OSError:
        moved = ""
    group = ""
    try:                                          # несекретные настройки из репозитория (config/settings.env)
        for line in (LIVE / "config" / "settings.env").read_text().splitlines():
            if line.startswith("TELEGRAM_GROUP_CHAT_ID="):
                group = line.split("=", 1)[1].strip()
    except OSError:
        pass
    group = group or (env.get("TELEGRAM_GROUP_CHAT_ID") or "").strip()
    return (moved if moved and group else group) or env.get("TELEGRAM_ALLOWED_CHAT_ID", "")


def tell(env: dict, text: str) -> None:
    print(text, flush=True)
    token = env.get("CRYPTO_TELEGRAM_BOT_TOKEN") or env.get("TELEGRAM_BOT_TOKEN")
    chat = update_chat(env)
    if not token or not chat:
        return
    try:
        import requests
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat, "text": text[:3500]}, timeout=20)
    except Exception as e:  # noqa: BLE001
        print(f"telegram: не отправилось ({type(e).__name__})", flush=True)


TEST_TIMEOUT = 1200                       # служба обновления даёт 30 минут; тесты на занятом сервере идут долго


MIN_FREE_MB = 300                        # 02.12 (В-11): меньше свободной памяти — тесты отложить, боты важнее


def free_mb() -> float | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def run_tests():
    """Тесты новой версии. None — не уложились по времени, памяти мало или их убил потолок памяти службы
    обновления (MemoryMax): это занятость сервера, а не ошибка версии.
    02.12 (В-11): тесты на сервере с 1 ГБ отняли память у ботов — цикл ботов стоял 09:44–10:03."""
    free = free_mb()
    if free is not None and free < MIN_FREE_MB:
        return None
    try:
        r = run(["nice", "-n", "19", str(PY), "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"], cwd=NEXT,
                timeout=TEST_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None
    return None if r.returncode < 0 else r


SLOW = HOME / ".tradebot_slow_tests"
STATE = HOME / ".tradebot_update_state.json"   # 01.12: что в main и что стоит — надзор зовёт Центр, если отстаём >30 мин


def save_state(new: str, deployed: str | None) -> None:
    import json
    ct = run(["git", "-C", str(SRC), "log", "-1", "--format=%ct"]).stdout.strip()
    try:
        STATE.write_text(json.dumps({"main": new, "main_ts": int(ct or 0), "deployed": deployed or "",
                                     "checked": int(time.time())}))
    except OSError:
        pass


def slow_count(commit: str) -> int:
    """Сколько раз подряд тесты этой версии не уложились по времени."""
    try:
        prev, n = SLOW.read_text().split()
        n = int(n) + 1 if prev == commit else 1
    except (OSError, ValueError):
        n = 1
    try:
        SLOW.write_text(f"{commit} {n}\n")
    except OSError:
        pass
    return n


def note(commit: str, what: str, tail: str) -> None:
    """Журнал попыток обновления (последние 20) — в ветку отчётов как latest/update_log.txt."""
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    entry = f"## {stamp} {commit[:8]}: {what}\n" + (tail.strip()[-1500:] + "\n" if tail.strip() else "")
    try:
        old = ULOG.read_text() if ULOG.exists() else ""
        entries = ["## " + x for x in old.split("## ") if x.strip()]
        ULOG.write_text("".join((entries + [entry])[-20:]))
    except OSError:
        pass
    print(f"{commit[:8]}: {what}", flush=True)


START_WAIT = 600   # 02.12: 7b28319e откатили по ложной тревоге — служба поднялась за ~6 мин (останов 90 с + загрузка свечей), окно было 5 мин


def restart_ok(since: float) -> bool:
    r = run(["sudo", "-n", "/usr/bin/systemctl", "restart", SERVICE], timeout=360)   # останов до 300 с (TimeoutStopSec)
    if r.returncode != 0:
        print("restart не удался:", r.stderr.strip()[-300:], flush=True)
        return False
    state = LIVE / "state" / "crypto" / "state.json"
    for _ in range(START_WAIT // 10):         # ждём признаков жизни (первый цикл: 49 монет арены + свечи 1/5/15 мин)
        time.sleep(10)
        alive = run(["/usr/bin/systemctl", "is-active", SERVICE]).stdout.strip() == "active"
        if not alive:
            continue
        if state.exists() and state.stat().st_mtime > since:
            return True
    return False


HELPER = Path("/usr/local/sbin/tradebot-apply-units")


def apply_units() -> str:
    """Службы и таймеры из deploy/ → systemd через помощника root (ставится один раз командой tradebot-setup)."""
    if not HELPER.exists():
        return ""
    r = run(["sudo", "-n", str(HELPER)], timeout=300)
    out = (r.stdout + r.stderr).strip()
    return "" if out in ("", "изменений нет") else out[-800:]


def settings_diff(old_file: Path, new_file: Path) -> str:
    """Что поменялось в config/settings.env (несекретные настройки, их видно в репозитории)."""
    from tradebot.repo_settings import read_env_file
    a, b = read_env_file(old_file), read_env_file(new_file)
    ch = [f"{k}: {a.get(k, '—')} → {b.get(k, '—')}" for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]
    return ("\nНастройки: " + "; ".join(ch)) if ch else ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    env = read_env(LIVE / ".env")
    remote = env.get("REPORTS_REPO", "").strip()
    if not remote:
        print("В .env нет REPORTS_REPO, автообновление выключено.")
        return 0
    ok, why = allowed(env)
    if not ok:
        print(why)
        return 0
    genv = git_env(KEY if KEY.exists() else None)
    if not (SRC / ".git").exists():
        r = run(["git", "clone", "-q", "--branch", "main", "--single-branch", remote, str(SRC)], env=genv)
    else:
        r = run(["git", "-C", str(SRC), "fetch", "-q", "origin", "main"], env=genv)
        if r.returncode == 0:
            r = run(["git", "-C", str(SRC), "reset", "-q", "--hard", "origin/main"])
    if r.returncode != 0:
        print("не удалось забрать main:", scrub(r.stderr.strip()[-300:], env_secrets(LIVE / ".env")))
        return 1
    new = run(["git", "-C", str(SRC), "rev-parse", "HEAD"]).stdout.strip()
    msg = run(["git", "-C", str(SRC), "log", "-1", "--format=%s"]).stdout.strip()
    deployed = MARK.read_text().strip() if MARK.exists() else None
    bad = set(BAD.read_text().split()) if BAD.exists() else set()
    what = decide(new, deployed, bad)
    save_state(new, deployed)
    print(f"в репозитории {new[:8]}, стоит {(deployed or 'нет')[:8]}: {what}")
    if what != "install" or a.dry_run:
        return 0

    # 1) собрать и проверить в отдельной папке
    shutil.rmtree(NEXT, ignore_errors=True)
    NEXT.mkdir(parents=True)
    sync_tree(SRC, NEXT)
    pip = run([str(PY), "-m", "pip", "install", "-q", "-r", str(NEXT / "requirements.txt")])
    if pip.returncode != 0:                   # сбой сети или PyPI — не вина версии: не заносим в отклонённые, попробуем позже
        note(new, "pip не поставил зависимости, попробую через 10 минут", pip.stderr)
        return 1
    tests = run_tests()
    if tests is not None and tests.returncode != 0:
        first = tests.stdout + tests.stderr
        tests = run_tests()                   # 01.12: на сервере тесты падали через раз — второй прогон отделяет сбой от ошибки
        if tests is not None and tests.returncode == 0:
            note(new, "тесты упали с первого раза и прошли со второго — ставлю, хвост первой попытки ниже", first)
    if tests is None:                         # не уложились по времени: сервер занят, версия не виновата
        note(new, f"тесты не уложились в {TEST_TIMEOUT // 60} мин (или серверу не хватило памяти), попробую через 10 минут", "")
        n = slow_count(new)
        if n == 2:                            # 01.12: Mercury 2.0 молча не ставился часами. Тревога — Центру (надзор
            note(new, "тесты дважды не уложились — Центр получит вызов «версия отстаёт»", "")   # видит отставание), не в группу
        return 1
    if tests.returncode != 0:
        with BAD.open("a") as f:
            f.write(new + "\n")
        tail = (tests.stdout + tests.stderr).strip()[-1500:]
        note(new, "тесты не прошли дважды — версия отклонена", tail)
        return 1

    # 2) копия текущей версии и установка новой
    backup = RELEASES / (deployed[:12] if deployed else time.strftime("before-%Y%m%d-%H%M"))
    backup.mkdir(parents=True, exist_ok=True)
    sync_tree(LIVE, backup)
    changes = settings_diff(backup / "config" / "settings.env", NEXT / "config" / "settings.env")
    sync_tree(NEXT, LIVE)
    units = apply_units()
    since = time.time()
    if restart_ok(since):
        MARK.write_text(new + "\n")
        save_state(new, new)
        note(new, "поставлено, служба работает", "")
        tell(env, f"🔄 Боты обновлены до {new[:8]}: {msg}\nТесты прошли, служба работает. Счёт и ключи не тронуты."
                  + changes + (f"\nСлужбы: {units}" if units else ""))
        for old in sorted(RELEASES.iterdir(), key=lambda p: p.stat().st_mtime)[:-5]:
            shutil.rmtree(old, ignore_errors=True)          # храним 5 последних копий
        return 0

    # 3) откат
    sync_tree(backup, LIVE)
    apply_units()
    with BAD.open("a") as f:
        f.write(new + "\n")
    note(new, f"служба не поднялась за {START_WAIT // 60} минут — откат на прошлую версию", "")
    back = restart_ok(time.time())
    if not back:                              # надзор внутри службы мёртв — звать людей больше некому
        tell(env, f"⚠️ Обновление {new[:8]} не запустилось, вернул прошлую версию, но служба не поднялась и после "
                  f"отката. Нужна проверка.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
