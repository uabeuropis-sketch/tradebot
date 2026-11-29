#!/bin/bash
# Разовая настройка (v1.16): после неё Claude меняет настройки, службы и таймеры сам, через GitHub.
# Запуск на сервере под root:  bash /home/bot/tradebot/deploy/tradebot-setup.sh
# Повторный запуск безопасен. Ключи и .env не трогает.
set -euo pipefail
if [ "$(id -u)" != "0" ]; then echo "Запусти под root"; exit 1; fi
D=/home/bot/tradebot/deploy
cd /home/bot/tradebot

echo "1/4 Помощник для служб и команда замены ключей"
install -m 755 -o root -g root "$D/tradebot-apply-units" /usr/local/sbin/tradebot-apply-units
install -m 755 -o root -g root "$D/tradebot-key" /usr/local/bin/tradebot-key

echo "2/4 Права bot (sudoers), с проверкой"
install -m 440 -o root -g root "$D/sudoers-tradebot" /etc/sudoers.d/tradebot.new
if visudo -cf /etc/sudoers.d/tradebot.new >/dev/null; then
  mv /etc/sudoers.d/tradebot.new /etc/sudoers.d/tradebot
else
  rm -f /etc/sudoers.d/tradebot.new; echo "ОШИБКА в sudoers, ничего не поменял"; exit 1
fi

echo "3/4 Службы и таймеры из репозитория"
/usr/local/sbin/tradebot-apply-units || true
systemctl enable --now tradebot-update.timer tradebot-export.timer >/dev/null 2>&1 || true

echo "4/4 Проверка"
sudo -u bot sudo -n /usr/local/sbin/tradebot-apply-units --check && echo "  bot может ставить службы: да"
systemctl list-timers 'tradebot-*' --no-pager | head -5
echo
echo "ГОТОВО. Дальше настройки меняет Claude через GitHub, ключи меняются командой: tradebot-key"
