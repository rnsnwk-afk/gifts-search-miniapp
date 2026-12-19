<p align="center">
  <a id="top"></a>
  <picture>
    <source media="(max-width: 576px) and (prefers-color-scheme: light)" srcset="docs/readme/compact-light.svg">
    <source media="(max-width: 576px)" srcset="docs/readme/compact.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/readme/cover-light.svg">
    <img src="docs/readme/cover.svg" alt="MAIN · GIFTS — Поиск подарков в Telegram" width="100%">
  </picture>
</p>

<p align="center">
  <a href="#start"><img src="docs/readme/start-blue.svg" alt="Запуск" width="112"></a> &nbsp;
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/archive/refs/heads/main.zip"><img src="docs/readme/zip.svg" alt="Скачать ZIP" width="147"></a> &nbsp;
  <a href="https://rnsnwk-afk.github.io/gifts-search-miniapp/"><img src="docs/showcase/site.svg" alt="Обзор" width="115"></a>
</p>

<p align="center"><strong>MAIN · GIFTS: Mini App для поиска коллекционных подарков Telegram</strong></p>

<p align="center">
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/actions/workflows/tests.yml"><img src="https://github.com/rnsnwk-afk/gifts-search-miniapp/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/Telethon-26A5E4?logo=telegram&logoColor=white" alt="Telethon">
  <img src="https://img.shields.io/badge/aiohttp-2C5BB4?logo=aiohttp&logoColor=white" alt="aiohttp">
  <img src="https://img.shields.io/badge/SQLite-003B57?logo=sqlite&logoColor=white" alt="SQLite">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-View_and_Reference-lightgrey" alt="View and Reference License"></a>
</p>

<p align="center">
  <a href="#stats">Статистика</a> · <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/discussions">Обсуждения</a> · <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/releases">Релизы</a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-search-miniapp/#flow"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/demo-light.svg"><img src="docs/showcase/demo.svg" alt="Коллекция → Поиск → Предложения" width="100%"></picture></a>
</p>

## <a><img src="docs/readme/search.svg" width="35" alt="" align="absmiddle"></a>О проекте

Текущий режим: **поиск по нажатию, без фонового трекера и групп**. Интерфейс опубликован: https://main-gifts-miniapp.rareclock21.chatgpt.site . Открывать из кнопки **Mini App** в @MainTRagent, чтобы Telegram передал подписанный вход.

## <a><img src="docs/readme/book.svg" width="35" alt="" align="absmiddle"></a>Поведение

- Пользователь с положительным балансом листингов нажимает «Найти листинги» (до 10). Один общий поиск обслуживает одновременные нажатия всех пользователей. Пока поиск идёт, повторные нажатия подключаются к нему. После завершения новое нажатие создаёт новую подборку без ранее показанных NFT.
- Telegram получает свежие страницы до десяти коллекций за поиск, по 20 объявлений; коллекции чередуются. Если Telegram или свежий кеш передал ID владельца, профиль проверяется до see.tg. Telegram часто возвращает только имя без ID, даже для публичного владельца: тогда ID и username получаются одним пакетом see.tg, после чего выполняются те же проверки. Отсутствие ID в Telegram само по себе не означает скрытого владельца. Скрытые владельцы see.tg, платные сообщения, рейтинг выше 4, шесть и более NFT в продаже исключаются. Проверки владельца объединены и кешируются на минуту.
- До 100 кандидатов отправляются **одним пакетным запросом** see.tg `/v1/gifts?ids=…`. До 10 прошедших все проверки результатов за один запрос; если известные владельцы заранее не прошли фильтры, платный запрос не выполняется. Для неизвестных Telegram ID один пакет необходим, чтобы узнать, кого проверять. Могут вернуться менее 10 подходящих лотов. Средние и дешёвые в приоритете.
- Общий интервал see.tg не меньше минуты, сохраняется при перезапуске. Каталог Telegram кешируется на час, обновляется только при поиске.
- Если все зрители закрыли/свернули приложение, клиенты отписываются. Следующие запросы источников останавливаются. Если уведомление потеряно, отсутствие зрителей определяется по тайм-ауту 45 секунд. Уже отправленный запрос нельзя отменить задним числом.
- Поиск доступен круглосуточно, только по запросу пользователей. /freeze и /unfreeze запрещают/разрешают ручной поиск, но не запускают фоновые запросы. Текущее состояние заморозки сохраняется.
- В карточках Mini App нет контактов владельца. «Забрать лот» закрепляет его за одним пользователем и отправляет полную карточку в личку бота. При закрытой личке предлагается Start бота.
- Занятие карточки не бронирует и не покупает NFT на маркете. Цена и владелец отражают момент проверки, возможна задержка индексации see.tg.

## <a><img src="docs/readme/plug.svg" width="35" alt="" align="absmiddle"></a>Привязка Telegram

`miniapp_auth.py` проверяет HMAC-SHA256 `Telegram.WebApp.initData`, дату авторизации и Telegram ID. Данные из `initDataUnsafe` не используются для разрешения доступа. Действия оплаченной подписки, занятия, выводы и админка авторизуются на сервере. Без Telegram-входа сайт показывает интерфейс, но не запускает поиск и не отдаёт личные данные. Контакты владельцев не возвращаются браузерными API вообще. Профили, подписки, рефералы, балансы и уже занятые лоты сохранены в прежней tracker.db по Telegram ID.

## <a><img src="docs/readme/tag.svg" width="35" alt="" align="absmiddle"></a>Пакеты листингов и рефералы

Новая продажа — **10 листингов за 0,5 TON; 30 за 1 TON; 100 за 3 TON**. Остаток не сгорает, пакеты суммируются. Для поиска нужен положительный доступный остаток; сам поиск и просмотр не списывают ничего. Один листинг списывается только после успешной доставки карточки с владельцем в личку. После десяти успешных получений пакет из десяти исчерпан. Сам NFT не продаётся ботом.

Адрес приёма прежний, в subscriptions.py. Каждый счёт имеет уникальный комментарий MAIN-… и действует час; этот час ограничивает только оплату счёта, не срок действия купленных листингов. В счёт записываются цена, количество и тип начисления, поэтому последующая смена цен не меняет выставленный счёт. Только finalized успешные входящие TON mainnet с подходящим комментарием и суммой не меньше цены, не bounced/emulated и старше 30 секунд. Платёж засчитывается один раз. Недоплаты, неверные комментарии/активы и запоздавшие платежи требуют ручного разбора; излишек не увеличивает пакет или реферальное начисление.

Журнал listing_credits хранит покупки (+10/+30/+100) и успешные выдачи (-1). Списание имеет уникальный lot_id и фиксируется одной транзакцией с lots.delivered. listing_holds резервирует единицу перед отправкой, атомарно проверяя свободный остаток. Это предотвращает перерасход последнего листинга при параллельных запросах. При явной ошибке Telegram резерв снимается, лот освобождается. При тайм-ауте результат доставки неопределён: списания нет, резерв сохраняется; повторная доставка доступна в «Мои лоты» и через Start бота, даже если свободный остаток равен нулю. Повторное получение уже доставленного лота не списывает ничего. Резервы и баланс переживают рестарт.

При переходе оплаченных старых подписок не было. Если оплатят ещё действующий ранее выставленный счёт на время/навсегда, он будет исполнен на прежних условиях. Старый оплаченный доступ и администратор сохраняют освобождение от списаний, купленные пакеты при этом не пропадают. Новые подписки на время не продаются.

Реферер фиксируется при первом запуске по персональной ссылке, саморефералы запрещены. За каждый подтверждённый пакет — 10% TON от цены на отдельный реферальный баланс. Занятия не начисляют бонус второй раз. Вывод TON от 2: заявка резервирует деньги; администратор переводит вручную с комментарием WD-…. Бот проверяет отправку с приёмного кошелька и успешное получение, затем закрывает заявку. Ключа самостоятельной подписи выплат нет. /reject_withdraw ID возвращает резерв неотправленной заявки.

<a id="start"></a>

## <a><img src="docs/readme/terminal.svg" width="35" alt="" align="absmiddle"></a>Запуск

```
.venv/bin/python -m unittest -q
.venv/bin/python main.py --check-session
.venv/bin/python -u main.py
```

Один экземпляр приложения. Сервер API aiohttp запускается в том же процессе на 127.0.0.1:8787. Telethon использует сессию `.secrets/ayu/account_02.session` из AyuGram; lotbot не используется. Сессия бота — publisher.session. Секреты и сессии исключены из Git, импортированные файлы имеют права 600.

Настройки .env:

- `APP_MODE=miniapp`, `MINIAPP_URL` — опубликованный адрес интерфейса.
- `MINIAPP_ORIGIN` — его точный HTTPS origin для CORS; `MINIAPP_PORT=8787`.
- `BOT_TOKEN`, `API_ID`, `API_HASH` — бот и параметры Telegram API.
- `USER_SESSION`, `USER_API_ID`, `USER_API_HASH`, `USER_DEVICE_MODEL`, `USER_SYSTEM_VERSION`, `USER_APP_VERSION` — сессия/параметры AyuGram.
- `SEE_TOKEN`, `ADMIN_IDS`; `CHAT_ID` сохранён для совместимости старого режима, в рабочем сценарии Mini App не используется.
- `TONCENTER_API_KEY` — необязательный ключ индексатора оплаты.

## <a><img src="docs/readme/globe.svg" width="35" alt="" align="absmiddle"></a>HTTPS и публикация

Статический интерфейс в `miniapp-site/dist`, хостинг Sites, его исходники в отдельном Git-репозитории. Бот, пользовательская сессия и база остаются на этом сервере. Только публичный `api_origin` записан в dist/config.json; токенов в интерфейсе нет.

Сейчас API опубликован через **временный Cloudflare Quick Tunnel** (`miniapp-tunnel.pid`, miniapp-tunnel.log), отдельный от процесса бота. Пока туннель жив, перезапуск бота адрес не меняет. После перезапуска самого туннеля URL может измениться: нужно обновить `dist/config.json` и опубликовать интерфейс заново. Для постоянной эксплуатации замените это постоянным HTTPS доменом/именованным туннелем. Локальный tunnel binary — bin/cloudflared, запуск: `bin/cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8787 --protocol http2`.

## <a><img src="docs/readme/check.svg" width="35" alt="" align="absmiddle"></a>Администрирование и проверки

Администратор 8662624186. /admin, /requests, /status, /freeze, /unfreeze работают в личке; финансовые разделы не открываются посторонним. В Mini App администратору доступны заморозка и краткие метрики. Полная статистика по дням МСК и за всё время сохраняется в request_metrics; просмотр не делает запросов к источникам. Учитываются запросы источников, кеш, отказы, общие поиски, успешные ответы/партии и найденные лоты; стоимость — только по заголовку X-Request-Cost.

Тесты покрывают подпись Telegram, подписки/рефералы/выплаты, ранние фильтры, общий поиск двух пользователей, один запрос see.tg на 100 кандидатов, отсутствие запроса при отказе, эксклюзивное занятие, получение лотов подряд, остановку без зрителей. UI проверен Chromium на мобильном/десктопном размере и на опубликованном адресе; для проверки входа использована подписанная тестовая авторизация администратора, без реальных переводов и без запуска платного поиска при заморозке.

Описание старого группового трекера сохранено в LEGACY_TRACKER.md. Его модули оставлены для совместимости и тестов, но в APP_MODE=miniapp циклы обхода, групповые публикации, приём заявок и кики не запускаются.

Если Telegram ID отсутствует в локальном кеше AyuGram, публичный username из see.tg используется для разрешения аккаунта. Полученный Telegram ID сверяется с see.tg, затем проверяются платные сообщения, рейтинг и продажи. Результаты с несовпадением не публикуются.
\nПакеты проверяются в test_listing_credits.py: десять получений и запрет одиннадцатого, повтор транзакции/выдачи, параллельные нажатия при одной единице, ошибки и тайм-аут доставки, восстановление резервов и отсутствие сгорания. /api/invoice/{memo} проверяет конкретный счёт своего пользователя, а не просто наличие любого старого остатка.\n
В каждой общей подборке — максимум один лот на коллекцию (по префиксу NFT slug). Кандидаты чередуются по коллекциям, отвергнутый кандидат допускает проверку следующего в той же коллекции. Один пакет до 100 кандидатов; при нехватке прошедших фильтры коллекций результат содержит меньше 10 лотов.

Покупка в Mini App: ползунок 1–1000 листингов, ручной ввод и быстрые значения. Цена рассчитывается сервером и сохраняется в счёте вместе с количеством: до 10 — 0,05 TON/шт.; 10–30 — от 0,5 до 1 TON; 30–100 — от 1 до 3 TON; свыше 100 — 0,03 TON/шт. Промежуточные суммы округляются вверх до 0,001 TON. Прежние пакеты бота и уже выписанные счета продолжают действовать.

## <a><img src="docs/readme/bell.svg" width="35" alt="" align="absmiddle"></a>Источник трекера

Администратор может выбрать режим в личке бота или в целевой группе.

- `/mode market` включает листинги Telegram. В Mini App поиск запускается по кнопке, в групповом трекере работает фоновый обход.
- `/nftadd https://t.me/nft/Collection-123` необязательно задаёт диапазон вручную. Номер в ссылке задаёт верхнюю границу выборки. В примере бот проверяет случайные номера от 1 до 123.
- `/mode nft` включает парсинг случайных NFT по коллекциям из каталога. Бот проверяет карточки через Telegram и отправляет ссылки в чат из `NFT_CHAT_ID`. Если переменная не задана, используется `CHAT_ID`. Поиск листингов на это время приостанавливается.
- `/status` показывает активный режим. Режим, границы выборки и опубликованные ссылки сохраняются в базе.

Бот пропускает недоступные ссылки и уже опубликованные NFT.

При `OWNER_FILTERS_ENABLED=paid` бот отсекает владельцев с платными сообщениями. Рейтинг Stars и количество NFT не проверяются. Для проверки платных сообщений нужен доступный профиль владельца.

---

<p align="center">
  <a href="https://t.me/cunemu"><img src="docs/readme/dm-blue.svg" alt="Написать в Telegram" width="222"></a>
</p>

<p align="center">
  <img src="docs/showcase/line.svg" alt="" width="100%">
</p>

<a id="stats"></a>

<details>
<summary><strong>Статистика проекта · языки, коммиты и календарь</strong></summary>

<p align="center">
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/stargazers"><img src="https://img.shields.io/github/stars/rnsnwk-afk/gifts-search-miniapp?style=flat&amp;label=%D0%B7%D0%B2%D1%91%D0%B7%D0%B4%D1%8B&amp;labelColor=202E3D&amp;color=6ca5ff" alt="Звёзды GitHub"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/forks"><img src="https://img.shields.io/github/forks/rnsnwk-afk/gifts-search-miniapp?style=flat&amp;label=%D1%84%D0%BE%D1%80%D0%BA%D0%B8&amp;labelColor=202E3D&amp;color=6ca5ff" alt="Форки GitHub"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/commits/main/"><img src="https://img.shields.io/github/last-commit/rnsnwk-afk/gifts-search-miniapp/main?style=flat&amp;label=%D0%BA%D0%BE%D0%BC%D0%BC%D0%B8%D1%82&amp;labelColor=202E3D&amp;color=6ca5ff" alt="Последнее изменение в main"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/tree/main"><img src="https://img.shields.io/github/repo-size/rnsnwk-afk/gifts-search-miniapp?style=flat&amp;label=%D1%80%D0%B0%D0%B7%D0%BC%D0%B5%D1%80&amp;labelColor=202E3D&amp;color=6ca5ff" alt="Размер репозитория"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/releases"><img src="https://img.shields.io/github/downloads/rnsnwk-afk/gifts-search-miniapp/total?style=flat&amp;label=%D0%B7%D0%B0%D0%B3%D1%80%D1%83%D0%B7%D0%BA%D0%B8&amp;labelColor=202E3D&amp;color=6ca5ff" alt="Загрузки вложений релизов"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/actions"><img src="https://github.com/rnsnwk-afk/gifts-search-miniapp/actions/workflows/pages/pages-build-deployment/badge.svg" alt="Публикация сайта"></a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-search-miniapp/#stats"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/chart-light.svg"><img src="docs/showcase/chart.svg" alt="8 коммитов в main. Языки проекта — Python" width="100%"></picture></a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-search-miniapp/#stats"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/grid-light.svg"><img src="docs/showcase/grid.svg" alt="Календарь активности. Активных дней — 2, рекорд подряд — 1" width="100%"></picture></a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-search-miniapp/#stats"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/events-light.svg"><img src="docs/showcase/events.svg" alt="Коммиты за последние 30 дней — 8" width="100%"></picture></a>
</p>

<p align="center">
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/tree/main"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/terminal-light.svg"><img src="docs/showcase/terminal.svg" alt="Клонировать gifts-search-miniapp через Git" width="100%"></picture></a>
</p>

Данные на 19 декабря 2026 г. Учтены коммиты в [основной ветке](https://github.com/rnsnwk-afk/gifts-search-miniapp/commits/main/). Доли языков рассчитаны по объёму кода в GitHub Linguist.

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-search-miniapp/#stats">Статистика на сайте</a> · <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/activity">Активность</a> · <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/actions">Сборки</a> · <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/releases">Релизы</a>
</p>

</details>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/rnsnwk-afk/"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/chase-light.svg"><img src="docs/showcase/chase.svg" alt="Все проекты severom" width="100%"></picture></a>
</p>

<p align="center">
  <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/discussions"><img src="docs/showcase/discuss.svg" alt="Обсудить" width="133"></a> &nbsp; <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/releases/tag/showcase-2026.12"><img src="docs/showcase/assets.svg" alt="Оформление" width="161"></a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/rnsnwk-afk/">Портфолио</a> · <a href="https://github.com/rnsnwk-afk/gifts-search-miniapp/releases">Релизы</a> · <a href="LICENSE">Лицензия</a> · <a href="docs/showcase/README.md">Об оформлении</a>
</p>

<p align="center">
  <a href="#top"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/footer-light.svg"><img src="docs/showcase/footer.svg" alt="Наверх" width="100%"></picture></a>
</p>
