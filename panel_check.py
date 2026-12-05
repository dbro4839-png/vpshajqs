"""
Проверка подключения к панели 3x-ui. Запуск: check.bat (или python panel_check.py).
Проверяет токен, показывает входящие подключения, создаёт тестового клиента
cr66_0, показывает ссылку подписки и сразу удаляет клиента.
"""
import os
import sys
import time

os.environ.setdefault("BOT_TOKEN", "check")
import bot  # noqa: E402

if not bot.XUI_URL or not bot.XUI_TOKEN:
    print("Не заданы XUI_URL или XUI_TOKEN. Заполните settings.bat.")
    sys.exit(1)

try:
    print("1. Проверяю доступ к панели (токен)...")
    inbounds = bot.xui_inbounds()
    print("   ок")

    print("2. Входящие подключения:")
    for ib in inbounds:
        print(f"   id={ib['id']}  {ib.get('remark', '')}  протокол={ib['protocol']}  "
              f"порт={ib.get('port')}  включено={ib.get('enable')}")
    all_clients = bot.xui_clients()
    template = bot.xui_template_client(all_clients)
    targets = bot.xui_target_inbounds(inbounds, template)
    print(f"   новые клиенты будут добавляться в подключения: {targets}")
    print(f"   клиентов в панели: {len(all_clients)}")

    print("3. Создаю тестового клиента на 1 час...")
    link = bot.create_subscription(0, int(time.time()) + 3600, 1)
    print("   ссылка подписки:", link)
    print("   (откройте её в браузере: должен показаться набор настроек)")

    print("4. Удаляю тестового клиента...")
    bot.xui_delete("cr66_0")
    print("   ок")
    print("\nВсё работает. Можно запускать start.bat")
except Exception as e:
    print("\nОШИБКА:", repr(e))
    print("Скопируйте этот текст и пришлите в чат (токены и пароли в нём нет).")
