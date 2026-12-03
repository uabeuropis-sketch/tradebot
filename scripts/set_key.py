"""Замена ключа или токена в .env одной командой (с v1.16). На сервере:  tradebot-key

Спрашивает, какой ключ менять, принимает его СКРЫТЫМ вводом (символы не видны, на экран и в журнал он не попадает),
проверяет у сервиса, что ключ рабочий, записывает в .env (права 600, остальные строки не трогает)
и перезапускает ботов. Показывает только начало ключа, как grep -o.

  tradebot-key            меню
  tradebot-key claude     сразу ключ Claude (ANTHROPIC_API_KEY)
  tradebot-key openai     ключ OpenAI (OPENAI_API_KEY, голосовые)
  tradebot-key telegram   токен бота Telegram
  tradebot-key alpaca     ключи Alpaca paper (два: Key ID и Secret)
  tradebot-key binance    ключи ДЕМО-фьючерсов Binance (зеркало сделок для TradersDiaries)
  tradebot-key bybit      ключи ДЕМО-счёта Bybit (создать внутри Demo Trading; счёт биржи для крипты, 03.12)
  tradebot-key bybit2     ключи второго ДЕМО-счёта Bybit — Сергея (параллельная торговля, 03.12)
  tradebot-key alpaca_crypto  ключи ОТДЕЛЬНОГО бумажного крипто-счёта Alpaca (второй счёт биржи для крипты, 03.12)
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
    # 02.12: демо-счёт Binance фьючерсов — зеркало сделок для дневника TradersDiaries (виртуальные деньги, не живые)
    "binance": ("Binance ДЕМО фьючерсы (зеркало для TradersDiaries)", ["BINANCE_DEMO_API_KEY", "BINANCE_DEMO_SECRET"],
                "binance.com → режим Demo Trading → Управление API → создать ключ"),
    # 03.12: демо Bybit — аккаунт Станислава, ключ создаётся ВНУТРИ режима Demo Trading
    "bybit": ("Bybit ДЕМО фьючерсы (Demo Trading)", ["BYBIT_DEMO_API_KEY", "BYBIT_DEMO_SECRET"],
              "bybit.com → аватар → Demo Trading → аватар → API → Create New Key"),
    # 03.12: второй демо Bybit — счёт Сергея, торгует параллельно с первым (масштаб от своего баланса)
    "bybit2": ("Bybit ДЕМО Сергея (Demo Trading, второй счёт)", ["BYBIT2_DEMO_API_KEY", "BYBIT2_DEMO_SECRET"],
               "bybit.com → аватар → Demo Trading → аватар → API → Create New Key (Contract: Orders + Positions, без вывода)"),
    # 03.12: второй счёт биржи для крипты — отдельный бумажный счёт Alpaca (не тот, где акции)
    "alpaca_crypto": ("Alpaca paper — отдельный крипто-счёт", ["ALPACA_CRYPTO_API_KEY", "ALPACA_CRYPTO_SECRET"],
                      "app.alpaca.markets → переключатель счетов → Open New Paper Account → API Keys"),
}
BINANCE_DEMO_URLS = ("https://demo-fapi.binance.com", "https://testnet.binancefuture.com")
FORMAT = {
    "ANTHROPIC_API_KEY": re.compile(r"^sk-ant-[A-Za-z0-9_-]{20,}$"),
    "OPENAI_API_KEY": re.compile(r"^sk-[A-Za-z0-9_-]{20,}$"),
    "TELEGRAM": re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,}$"),
    "ALPACA_API_KEY": re.compile(r"^[A-Z0-9]{16,40}$"),
    "ALPACA_SECRET_KEY": re.compile(r"^[A-Za-z0-9/+]{30,60}$"),
    "ALPACA_CRYPTO_API_KEY": re.compile(r"^[A-Z0-9]{16,40}$"),
    "ALPACA_CRYPTO_SECRET": re.compile(r"^[A-Za-z0-9/+]{30,60}$"),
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
        elif name == "binance":
            return check_binance(values)
        elif name == "bybit":
            return check_bybit(values)
        elif name == "bybit2":
            if values["BYBIT2_DEMO_API_KEY"] == current(read_lines()).get("BYBIT_DEMO_API_KEY", "~"):
                return False, "это ключ первого демо-счёта Bybit — нужен ключ второго счёта (Сергея)"
            return check_bybit({"BYBIT_DEMO_API_KEY": values["BYBIT2_DEMO_API_KEY"],
                                "BYBIT_DEMO_SECRET": values["BYBIT2_DEMO_SECRET"]})
        elif name == "alpaca_crypto":
            if values["ALPACA_CRYPTO_API_KEY"] == current(read_lines()).get("ALPACA_API_KEY", "~"):
                return False, "это ключ счёта акций — нужен ключ ОТДЕЛЬНОГО бумажного счёта"
            r = requests.get("https://paper-api.alpaca.markets/v2/account", timeout=20,
                             headers={"APCA-API-KEY-ID": values["ALPACA_CRYPTO_API_KEY"],
                                      "APCA-API-SECRET-KEY": values["ALPACA_CRYPTO_SECRET"]})
        else:
            return True, "проверка для этого ключа не предусмотрена"
    except Exception as e:  # noqa: BLE001 — текст ошибки может содержать адрес с токеном, его не печатаем
        return False, f"нет связи с сервисом ({type(e).__name__})"
    if r.ok:
        return True, "сервис принял ключ"
    return False, f"сервис ответил {r.status_code} (ключ не принят)"


def check_bybit(values: dict) -> tuple[bool, str]:
    """Подписанный запрос баланса на ДЕМО-адресе Bybit. 403 — Bybit закрыт для страны сервера (США)."""
    import hashlib
    import hmac
    import requests
    ts, rw, q = str(int(time.time() * 1000)), "10000", "accountType=UNIFIED&coin=USDT"
    sig = hmac.new(values["BYBIT_DEMO_SECRET"].encode(), (ts + values["BYBIT_DEMO_API_KEY"] + rw + q).encode(),
                   hashlib.sha256).hexdigest()
    try:
        r = requests.get(f"https://api-demo.bybit.com/v5/account/wallet-balance?{q}", timeout=20, headers={
            "X-BAPI-API-KEY": values["BYBIT_DEMO_API_KEY"], "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": rw,
            "X-BAPI-SIGN": sig})
    except Exception as e:  # noqa: BLE001
        return False, f"нет связи с демо Bybit ({type(e).__name__})"
    if r.status_code == 403:
        return False, "Bybit закрыт для страны сервера (403): сервер должен стоять вне США (Франкфурт)"
    try:
        d = r.json()
    except ValueError:
        d = {}
    if d.get("retCode") == 0:
        usdt = "?"
        for acc in (d.get("result") or {}).get("list", []):
            for c in acc.get("coin", []):
                if c.get("coin") == "USDT":
                    usdt = c.get("walletBalance")
        return True, f"демо Bybit принял ключ, USDT на демо: {usdt}"
    return False, (f"демо Bybit не принял ключ: {d.get('retMsg', r.status_code)}. Ключ должен быть создан ВНУТРИ "
                   "Demo Trading, а адрес сервера — в списке разрешённых")


def check_binance(values: dict) -> tuple[bool, str]:
    """Подписанный запрос баланса демо-фьючерсов. 451/403 — Binance закрыт для страны сервера (США)."""
    import hashlib
    import hmac
    import requests
    notes = []
    for base in BINANCE_DEMO_URLS:
        q = f"timestamp={int(time.time() * 1000)}&recvWindow=10000"
        sig = hmac.new(values["BINANCE_DEMO_SECRET"].encode(), q.encode(), hashlib.sha256).hexdigest()
        try:
            r = requests.get(f"{base}/fapi/v2/balance?{q}&signature={sig}", timeout=20,
                             headers={"X-MBX-APIKEY": values["BINANCE_DEMO_API_KEY"]})
        except Exception as e:  # noqa: BLE001
            notes.append(f"{base.split('//')[1]}: нет связи ({type(e).__name__})")
            continue
        if r.ok:
            usdt = next((b.get("balance") for b in r.json() if b.get("asset") == "USDT"), "?")
            return True, f"демо-счёт принял ключ ({base.split('//')[1]}), USDT на демо: {usdt}"
        if r.status_code in (403, 451):
            notes.append(f"{base.split('//')[1]}: Binance закрыт для страны сервера ({r.status_code})")
        else:
            notes.append(f"{base.split('//')[1]}: ответ {r.status_code}")
    return False, "; ".join(notes)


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
        print("Не понял. Варианты: claude, openai, telegram, alpaca, alpaca_crypto, binance, bybit, other, show")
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
