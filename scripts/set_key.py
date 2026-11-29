"""Замена ключа или токена в .env одной командой (с v1.16). На сервере:  tradebot-key

Спрашивает, какой ключ менять, принимает его СКРЫТЫМ вводом (символы не видны, на экран и в журнал он не попадает),
проверяет у сервиса, что ключ рабочий, записывает в .env (права 600, остальные строки не трогает)
и перезапускает ботов. Показывает только начало ключа, как grep -o.

  tradebot-key            меню
  tradebot-key claude     сразу ключ Claude (ANTHROPIC_API_KEY)
  tradebot-key openai     ключ OpenAI (OPENAI_API_KEY, голосовые)
  tradebot-key telegram   токен бота Telegram
  tradebot-key alpaca     ключи Alpaca paper (два: Key ID и Secret)
  tradebot-key show       какие ключи заданы (только начало)
"""
from __future__ import annotations

import getpass
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
BACKUP = Path.home() / ".tradebot_env.bak"
# Переключатели живых денег этой командой не меняются: только вместе с Claude и по явному «да»
FORBIDDEN = {"CRYPTO_MODE", "ALPACA_PAPER", "LIVE_TRADING_CONFIRMED", "AUTO_UPDATE_LIVE"}

KINDS = {
    "claude": ("Claude (Anthropic)", ["ANTHROPIC_API_KEY"], "https://console.anthropic.com/settings/keys"),
    "openai": ("OpenAI (голосовые)", ["OPENAI_API_KEY"], "https://platform.openai.com/api-keys"),
    "telegram": ("Токен бота Telegram", [None], "в Telegram: @BotFather → /mybots → бот → API Token"),
    "alpaca": ("Alpaca paper", ["ALPACA_API_KEY", "ALPACA_SECRET_KEY"], "https://app.alpaca.markets/paper/dashboard/overview"),
}
FORMAT = {
    "ANTHROPIC_API_KEY": re.compile(r"^sk-ant-[A-Za-z0-9_-]{20,}$"),
    "OPENAI_API_KEY": re.compile(r"^sk-[A-Za-z0-9_-]{20,}$"),
    "TELEGRAM": re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,}$"),
    "ALPACA_API_KEY": re.compile(r"^[A-Z0-9]{16,40}$"),
    "ALPACA_SECRET_KEY": re.compile(r"^[A-Za-z0-9/+]{30,60}$"),
}


def read_lines() -> list[str]:
    return ENV.read_text(errors="replace").splitlines() if ENV.exists() else []


def current(lines: list[str]) -> dict:
    out = {}
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            out[k.strip()] = v.split(" #")[0].strip().strip('"').strip("'")
    return out


def preview(v: str) -> str:
    if not v:
        return "не задан"
    return f"{v[:7]}… ({len(v)} символов)"


def set_values(lines: list[str], values: dict) -> list[str]:
    """Заменить строки KEY=… (дубли убрать) или дописать в конец. Комментарии и порядок остальных строк не трогаем."""
    out, done = [], set()
    for line in lines:
        s = line.strip()
        k = s.split("=", 1)[0].strip() if ("=" in s and not s.startswith("#")) else None
        if k in values:
            if k in done:
                continue
            out.append(f"{k}={values[k]}")
            done.add(k)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in done]
    return out


def write_env(lines: list[str]) -> None:
    if ENV.exists():
        BACKUP.write_text(ENV.read_text())
        os.chmod(BACKUP, 0o600)
    tmp = ENV.with_name(".env.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines).rstrip("\n") + "\n")
    os.replace(tmp, ENV)
    os.chmod(ENV, 0o600)


def check(name: str, values: dict) -> tuple[bool, str]:
    """Спросить сам сервис, рабочий ли ключ. Ключ уходит только туда, кому он принадлежит."""
    import requests
    try:
        if name == "claude":
            r = requests.get("https://api.anthropic.com/v1/models", timeout=20,
                             headers={"x-api-key": values["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
        elif name == "openai":
            r = requests.get("https://api.openai.com/v1/models", timeout=20,
                             headers={"Authorization": f"Bearer {values['OPENAI_API_KEY']}"})
        elif name == "telegram":
            tok = next(iter(values.values()))
            r = requests.get(f"https://api.telegram.org/bot{tok}/getMe", timeout=20)
            if r.ok:
                return True, "бот @" + (r.json().get("result") or {}).get("username", "?")
        elif name == "alpaca":
            r = requests.get("https://paper-api.alpaca.markets/v2/account", timeout=20,
                             headers={"APCA-API-KEY-ID": values["ALPACA_API_KEY"],
                                      "APCA-API-SECRET-KEY": values["ALPACA_SECRET_KEY"]})
        else:
            return True, "проверка для этого ключа не предусмотрена"
    except Exception as e:  # noqa: BLE001 — текст ошибки может содержать адрес с токеном, его не печатаем
        return False, f"нет связи с сервисом ({type(e).__name__})"
    if r.ok:
        return True, "сервис принял ключ"
    return False, f"сервис ответил {r.status_code} (ключ не принят)"


def restart() -> str:
    r = subprocess.run(["sudo", "-n", "/usr/bin/systemctl", "restart", "tradebot-crypto"],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return "⚠️ Перезапустить не смог. Выполни: systemctl restart tradebot-crypto"
    for _ in range(12):
        time.sleep(5)
        st = subprocess.run(["/usr/bin/systemctl", "is-active", "tradebot-crypto"], capture_output=True, text=True).stdout
        if st.strip() == "active":
            return "✅ Боты перезапущены и работают. В Telegram придёт «Крипто-боты запущены»."
    return "⚠️ Служба не поднялась за минуту. Проверь: systemctl status tradebot-crypto"


def ask(prompt: str) -> str:
    return getpass.getpass(prompt).strip()


def pick() -> str:
    print("Какой ключ меняем?")
    names = list(KINDS) + ["other", "show"]
    labels = [KINDS[n][0] for n in KINDS] + ["Другая строка .env (по имени)", "Только показать, что задано"]
    for i, lab in enumerate(labels, 1):
        print(f"  {i}) {lab}")
    a = input("Цифра и Enter: ").strip()
    return names[int(a) - 1] if a.isdigit() and 1 <= int(a) <= len(names) else ""


def main(argv: list[str]) -> int:
    if os.geteuid() == 0:                      # под root .env стал бы чужим для ботов
        os.execvp("sudo", ["sudo", "-u", "bot", sys.executable, __file__, *argv])
    lines = read_lines()
    env = current(lines)
    name = (argv[0].lower() if argv else "") or pick()
    if name == "show":
        for k in sorted(env):
            if re.search(r"KEY|SECRET|TOKEN|PASSWORD", k):
                print(f"  {k}: {preview(env[k])}")
        return 0
    if name not in KINDS and name != "other":
        print("Не понял. Варианты: claude, openai, telegram, alpaca, other, show")
        return 1
    if name == "other":
        key = input("Имя строки (например TELEGRAM_GROUP_CHAT_ID): ").strip().upper()
        if not re.match(r"^[A-Z][A-Z0-9_]*$", key):
            print("Имя только из заглавных латинских букв, цифр и _")
            return 1
        if key in FORBIDDEN:
            print("Это переключатель живых денег. Он меняется только вместе с Claude и по твоему явному «да».")
            return 1
        keys, title, where = [key], key, ""
    else:
        title, keys, where = KINDS[name]
        if keys == [None]:
            keys = ["CRYPTO_TELEGRAM_BOT_TOKEN" if env.get("CRYPTO_TELEGRAM_BOT_TOKEN") else "TELEGRAM_BOT_TOKEN"]
    print(f"\n{title}. Где взять: {where}" if where else f"\n{title}")
    print("Вставь значение (Cmd+V) и нажми Enter. Символы на экране НЕ появятся — так и задумано.\n")
    values = {}
    for k in keys:
        v = ask(f"{k} (сейчас {preview(env.get(k, ''))}): ")
        if not v:
            print("Пусто — ничего не меняю.")
            return 1
        if any(c.isspace() for c in v):
            print("В ключе пробел или перенос строки — похоже, скопировалось лишнее. Попробуй ещё раз.")
            return 1
        fmt = FORMAT.get("TELEGRAM" if name == "telegram" else k)
        if fmt and not fmt.match(v):
            print(f"⚠️ Не похоже на {k}: начинается с «{v[:4]}…», длина {len(v)}.")
            if input("Всё равно записать? (да/нет): ").strip().lower() not in ("да", "д", "yes", "y"):
                return 1
        values[k] = v
    if name in KINDS:
        ok, why = check(name, values)
        print(("✅ " if ok else "❌ ") + why)
        if not ok and input("Ключ не прошёл проверку. Всё равно записать? (да/нет): ").strip().lower() not in ("да", "д", "yes", "y"):
            print("Ничего не изменил.")
            return 1
    write_env(set_values(lines, values))
    for k, v in values.items():
        print(f"Записал {k}: {preview(v)}")
    print("Старая версия .env сохранена в ~/.tradebot_env.bak (права 600).")
    print(restart())
    if name in ("claude", "openai", "telegram"):
        print("Не забудь удалить (Revoke) СТАРЫЙ ключ там же, где взял новый, — тогда засвеченный станет бесполезен.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (KeyboardInterrupt, EOFError):
        print("\nОтменено, ничего не изменил.")
        sys.exit(1)
