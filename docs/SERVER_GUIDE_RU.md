# Как поставить ботов на сервер (пошагово, без опыта)

Итог: маленький сервер в США работает круглосуточно, боты торгуют на бумаге по живым ценам Coinbase,
а ты управляешь ими из Telegram. Стоит около $5–7 в месяц. На всё уйдёт примерно час.

Аккаунты, пароли и ключи создаёшь только ты. Никому их не пересылай, мне тоже. Они живут только в файле `.env` на сервере.

---

## Шаг 1. Telegram-бот (5 минут, с телефона)

1. В Telegram найди **@BotFather**, отправь `/newbot`, придумай имя, например `stas_crypto_bot`.
2. BotFather пришлёт **токен** (длинная строка с двоеточием). Сохрани его в заметки, он понадобится в шаге 6.
3. Напиши своему новому боту любое сообщение (иначе он не сможет тебе писать).
4. Найди **@userinfobot**, нажми Start. Он покажет твой **Id**, это число. Это `TELEGRAM_ALLOWED_CHAT_ID`.
   Бот будет слушать только этот номер, все остальные сообщения игнорируются.

Если старый пульт Alpaca тоже будет работать, сделай для крипты отдельного бота: у одного токена может быть только один слушатель.

## Шаг 2. Сервер

Подойдёт любой из двух, оба надёжные:

| Провайдер | Тариф | Цена | Где выбрать |
|---|---|---|---|
| **DigitalOcean** | Basic Droplet, 1 ГБ памяти | ~$6/мес | регион New York |
| **Hetzner Cloud** | CPX11 или CX22 | ~$5/мес | регион Ashburn (США) |

Регион в США выбираем потому, что торговать позже будем через американский Coinbase.

При создании сервера:
- Система: **Ubuntu 24.04**.
- Вход: **SSH-ключ** (надёжнее пароля). Ключ делается на Маке так:
  1. Открой программу «Терминал».
  2. Вставь `ssh-keygen -t ed25519` и нажимай Enter на все вопросы.
  3. Вставь `cat ~/.ssh/id_ed25519.pub`, скопируй всю строку и вставь её на сайте провайдера в поле «SSH key».
- После создания сайт покажет **IP-адрес** сервера (вида `203.0.113.10`). Дальше пишу его как `IP`.

## Шаг 3. Первый вход и подготовка (копируй команды по одной)

В Терминале на Маке:
```
ssh root@IP
```
На вопрос `Are you sure…` ответь `yes`. Ты на сервере. Дальше:
```
apt update && apt -y upgrade
apt -y install python3-venv python3-pip unzip ufw git
ufw allow OpenSSH && ufw --force enable
adduser --disabled-password --gecos "" bot
mkdir -p /home/bot/.ssh && cp ~/.ssh/authorized_keys /home/bot/.ssh/ && chown -R bot:bot /home/bot/.ssh
timedatectl set-timezone UTC
exit
```

## Шаг 4. Залить код

На Маке (архив `tradebot_v1.6.zip` скачай из проекта в «Загрузки»):
```
scp ~/Downloads/tradebot_v1.6.zip bot@IP:~
ssh bot@IP
unzip tradebot_v1.6.zip && cd tradebot
```
В папке должны быть `CLAUDE.md` и `scripts` (проверь командой `ls`).

## Шаг 5. Установить и проверить
```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
```
Должно быть написано `passed` без `failed`.

## Шаг 6. Файл с ключами `.env`
```
cp .env.example .env
nano .env
```
Заполни только это (стрелками до строки, вписать значение после `=`):
- `TELEGRAM_BOT_TOKEN=` токен из шага 1 (или `CRYPTO_TELEGRAM_BOT_TOKEN=`, если бот отдельный)
- `TELEGRAM_ALLOWED_CHAT_ID=` твой Id
- `CRYPTO_MODE=paper` (не менять)
- `CRYPTO_LEVERAGE=4` (наш агрессивный вариант на бумаге)

Сохранить: `Ctrl+O`, Enter, выйти: `Ctrl+X`. Закрыть файл от чужих глаз:
```
chmod 600 .env
```
Ключи Coinbase сейчас **не нужны**: бумажный режим берёт публичные цены.

По желанию: `ANTHROPIC_API_KEY=` (ключ с console.anthropic.com). Тогда ежедневный разбор журнала пишет Claude, это несколько центов в день. Без ключа приходит сводка цифрами.

## Шаг 7. Пробный запуск
```
.venv/bin/python scripts/run_crypto.py
```
Через 1–2 минуты в Telegram придёт «🤖 Крипто-боты запущены…». Отправь боту `/status`. Работает? Останови: `Ctrl+C`.

## Шаг 8. Включить круглосуточную работу
```
exit
ssh root@IP
cp /home/bot/tradebot/deploy/tradebot-crypto.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tradebot-crypto
systemctl status tradebot-crypto
```
Зелёное `active (running)` значит всё работает. Сервис сам поднимется после перезагрузки или сбоя.

## Шаг 9. Повседневное

| Что | Команда (на сервере под root) |
|---|---|
| Живой журнал | `journalctl -u tradebot-crypto -f` (выход `Ctrl+C`) |
| Перезапуск | `systemctl restart tradebot-crypto` |
| Остановить совсем | `systemctl stop tradebot-crypto` |
| Журнал сделок | `/home/bot/tradebot/state/crypto/journal.csv` |

Управление каждый день из Telegram: `/status`, `/positions`, `/report`, `/week`, `/brain`, `/pause`, `/resume`, `/kill`.
Дневной отчёт приходит сам около 20:00 по Флориде, недельный разбор раз в 7 дней.

## Шаг 10. Обновление на новую версию
На Маке: `scp ~/Downloads/tradebot_v1.X.zip bot@IP:~`, затем:
```
ssh root@IP
systemctl stop tradebot-crypto
su - bot
cp -r tradebot/state ~/state_backup_$(date +%F)
unzip -o tradebot_v1.X.zip
cd tradebot && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m pytest -q
exit
systemctl start tradebot-crypto
```
Файл `.env` и папка `state` при обновлении не трогаются: боты продолжат с того же счёта.
После шага 12 этот шаг больше не нужен: сервер обновляется сам.

## Шаг 11. Доступ знакомому только на просмотр (с v1.5)
Знакомый увидит `/status`, `/positions`, `/report`, `/week`, `/brain` и будет получать дневные и недельные
отчёты и тревоги. На `/pause`, `/resume`, `/kill` и другие управляющие команды бот вежливо откажет.
1. Знакомый находит в Telegram бота «Mercury Trading» и пишет ему `/start` (без этого бот не сможет ему писать).
2. Знакомый пишет `@userinfobot`, тот отвечает его **Id** (число). Знакомый присылает Id тебе.
3. На сервере под root:
```
nano /home/bot/tradebot/.env
```
Стрелками дойди до строки `TELEGRAM_ALLOWED_CHAT_ID=...`, нажми `Ctrl+E` (курсор в конец строки), `Enter`
и впиши новую строку `TELEGRAM_VIEWER_CHAT_IDS=его_Id` (несколько зрителей через запятую).
Сохрани: `Ctrl+O`, затем `Enter`. Выйди: `Ctrl+X`. Потом `systemctl restart tradebot-crypto`.
Убрать доступ: стереть Id из этой строки и снова `systemctl restart tradebot-crypto`.

## Шаг 12. Claude сам видит результаты и сам ставит обновления (с v1.6)

Что получится:
- **Раз в час** сервер кладёт в твой закрытый репозиторий GitHub (ветка `reports`) журнал сделок, решения мозга,
  состояние счёта, сводку и последние строки журнала службы. `.env` туда не попадает никогда, а всё похожее
  на токены и ключи заменяется на `***` (это проверяют тесты).
- **Раз в 30 минут** сервер смотрит ветку `main` того же репозитория. Если Claude выложил новую версию,
  сервер прогоняет все тесты, ставит её, перезапускает ботов и проверяет, что они живы. Не ожили значит
  автоматический откат на прошлую версию. Обо всём приходит сообщение в Telegram.
- Ключ сервера даёт доступ **только к этому одному репозиторию**. К деньгам, бирже и Telegram он отношения не имеет.
- На живых деньгах автообновление выключается само (пока в `.env` нет `AUTO_UPDATE_LIVE=yes`).
  Выключить его совсем: строка `AUTO_UPDATE=off` в `.env`.

### 12.1. Репозиторий на GitHub (в браузере)
1. github.com → справа вверху «+» → **New repository**.
2. Имя `tradebot`, выбрать **Private**, больше ничего не отмечать, **Create repository**.
3. Дать Claude доступ к нему: https://github.com/apps/claude/installations/select_target →
   свой аккаунт → «Only select repositories» → добавить `tradebot` → **Save**.

### 12.2. Подготовка сервера (под root, команды по одной)
```
ssh root@IP
apt -y install git
usermod -aG systemd-journal bot
install -m 440 /home/bot/tradebot/deploy/sudoers-tradebot /etc/sudoers.d/tradebot
visudo -c
```
Последняя команда должна сказать `parsed OK`. Это разрешает пользователю bot **только** перезапускать ботов.

### 12.3. Ключ сервера для репозитория
```
su - bot
ssh-keygen -t ed25519 -N "" -f ~/.ssh/reports_key -C tradebot-server
cat ~/.ssh/reports_key.pub
```
Скопируй всю строку, начинается с `ssh-ed25519`. На GitHub: репозиторий `tradebot` → **Settings** →
слева **Deploy keys** → **Add deploy key**. Title: `server`, в Key вставь строку, **обязательно** поставь галочку
**Allow write access**, затем **Add key**.

### 12.4. Адрес репозитория в .env (без nano, одной командой)
```
printf '\nREPORTS_REPO=git@github.com:uabeuropis-sketch/tradebot.git\n' >> ~/tradebot/.env
```

### 12.5. Первая выгрузка вручную
```
cd ~/tradebot && .venv/bin/python scripts/export_reports.py
```
В конце должно быть `отправлено`. На GitHub в репозитории в ветке `reports` появится папка `latest`.
```
exit
```

### 12.6. Включить таймеры (под root)
```
cp /home/bot/tradebot/deploy/tradebot-export.* /home/bot/tradebot/deploy/tradebot-update.* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tradebot-export.timer tradebot-update.timer
systemctl list-timers 'tradebot*'
```
Должны быть видны две строки с временем следующего запуска.

| Что | Команда (под root) |
|---|---|
| Последняя выгрузка | `journalctl -u tradebot-export -n 20` |
| Последнее обновление | `journalctl -u tradebot-update -n 30` |
| Выгрузить прямо сейчас | `systemctl start tradebot-export` |
| Выключить автообновление | `systemctl disable --now tradebot-update.timer` |
| Копии прошлых версий | `/home/bot/releases/` (5 последних) |

## Шаг 13. Партнёр: вопросы ИИ, голос, заявки на изменения (с v1.11)
Партнёр видит всё, что видишь ты, плюс:
- `/trades` — последние сделки с пояснениями: цена входа и выхода, почему бот вошёл, что решил мозг, результат;
- любой вопрос простым текстом или голосовым («почему вошли в SOL?»): отвечает Claude по данным бота;
- `/idea текст` — идея по стратегии, приходит тебе заявкой и пишется в `state/crypto/requests.csv`;
- `/pause`, `/leverage 2` и другие управляющие команды не выполняются сразу, а приходят тебе:
  `📝 Заявка №1 …`. Ты отвечаешь `/approve 1` (выполнить) или `/reject 1` (отказать), `/requests` — список.
ИИ в Telegram только объясняет и ничего сам не меняет. Правки стратегии по-прежнему идут через проверку на истории.

Настройка (на сервере под root, по одной команде):
```
printf '\nTELEGRAM_PARTNER_CHAT_IDS=его_Id\n' >> /home/bot/tradebot/.env
```
Для вопросов текстом нужен `ANTHROPIC_API_KEY` (console.anthropic.com), для голосовых `OPENAI_API_KEY`
(platform.openai.com). Ключи вписываешь сам через `nano /home/bot/tradebot/.env`, в чат их не пересылай.
Потом `systemctl restart tradebot-crypto`.

Что ещё приходит в Telegram с v1.11 (владельцу, партнёру и зрителям):
- микроотчёт по каждой сделке с номером (№15, у арены №А-3; база всех сделок `state/crypto/trades.csv`, карточка по номеру `/trade 15`): 🟢 открыта, ➕ добор, ➖ частично закрыта, 🔴 закрыта — цена, почему, решение мозга, итог с комиссией.
  Слишком много сообщений? В `.env` строка `TRADE_ALERTS=close` (только закрытия) или `off`;
- итог дня в 20:30 по Минску (`REPORT_TIME_UTC=17:30`): счёт, сделки за сутки, плюс/минус, комиссии, лучшая и худшая;
- тревога «нет цен» только если молчат ВСЕ монеты дольше 15 минут (редкие монеты без сделок Coinbase не присылает, это не сбой);
- в 21:00 по Минску (`FEEDBACK_TIME_UTC=18:00`) бот сам спрашивает партнёра о выводах дня, ответ пишет в `state/crypto/feedback.csv`
  и пересылает владельцу; в любое время можно `/feedback текст`;
- кнопка «Меню» с командами, у каждой роли свой список.
Переписка с ботом (`chat.csv`), заявки и отзывы раз в час уходят в выгрузку отчётов, их читает Claude.

## Шаг 14. Общая группа «ты + партнёр + бот» (с v1.12)
Все видят отчёты, сделки и вопросы друг друга в одном чате. В группе бот отвечает, только когда к нему обращаются:
команда (`/status`), `@имя_бота` в тексте, ответ на его сообщение или слово «бот» в начале. Обычный разговор людей
он не перебивает, но пишет в журнал `chat.csv`, его читает Claude.
1. @BotFather → `/setprivacy` → Mercury Trading → **Disable** (иначе бот в группе видит только команды). Делать ДО шага 2.
2. В Telegram: «Новая группа», добавь партнёра и бота Mercury Trading.
3. В группе напиши `/chatid`: бот ответит строкой `TELEGRAM_GROUP_CHAT_ID=-100…`.
4. На сервере под root: `printf '\nTELEGRAM_GROUP_CHAT_ID=-100…\n' >> /home/bot/tradebot/.env` (подставь число из шага 3),
   потом `systemctl restart tradebot-crypto`.
Журнал работы Claude (брифинги, решения, изменения ботов, итог дня) бот сам забирает из ветки `journal`
раз в 5 минут и публикует в группу, ничего настраивать не нужно (используется тот же ключ, что у выгрузки). Подробно: `docs/JOURNAL_RU.md`.
Если Telegram когда-нибудь сменит группе Id (бывает при включении некоторых настроек группы), повтори шаги 3–4.

## Если что-то не так
- **Не приходят сообщения:** проверь токен и Id в `.env` и что ты писал боту первым. Смотри `journalctl -u tradebot-crypto -n 50`.
- **«Нет свежих цен»:** временный сбой Coinbase или сети; боты сами не открывают новые сделки, пока данные не вернутся.
- **Хочу начать бумажный счёт заново:** `systemctl stop tradebot-crypto`, переименуй `state/crypto` в `state/crypto_old`, запусти снова.

Живые деньги этот код не трогает. Режим `CRYPTO_MODE=live` пока просто откажется запускаться.
Подключим его только после 4–8 недель бумаги и твоего явного «да».
