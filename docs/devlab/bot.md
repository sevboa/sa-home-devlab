# Бот devlab

## Обзор

Модуль `src/sa_home_devlab/bot/` содержит интеграцию с Telegram-ботом для управления заданиями devlab и уведомлений о статусе.

## Компоненты

### spec.py

Определяет спецификацию бота `BOT` с командой `/jobs`, роутером `"devlab"` и хуками `on_start`/`on_stop` для запуска `DevlabNotifier`.

- `build_router(ctx: BotContext) -> Router` — создаёт роутер с хендлерами `/jobs`, `dj:*` и `dl:*`
- `_on_start(ctx)` — запускает `DevlabNotifier`
- `_on_stop(ctx)` — останавливает `DevlabNotifier`

### handlers.py

Хендлеры для команд бота:

- `handle_jobs(message, ctx)` — показывает список активных заданий
- `handle_jobs_callback(callback, ctx)` — кнопки и ссылки `dj:*`: `p` страница, `c` карточка,
  `t` файл task.md, `s` подтверждение остановки, `S`/`r`/`u` остановить, отпустить, продолжить
- `handle_dl_callback(callback, ctx)` — кнопки уведомлений `dl:*`

Хаб зовётся через `ask_hub`: отказ хаба (`ProtoError`) и недоступность показываются владельцу
тостом-алертом, а не исключением.

### notifier.py

`DevlabNotifier` — фоновая задача для опроса inbox хаба и отправки уведомлений подписанным чатам.
Получатели — подписки бота, принимающие событие `devlab_notice`; порча базы и git хаба идёт событиями
`devlab_hub_db_corrupt` и `devlab_hub_git_corrupt`. Чат отключается через `except_event_types`.

- `tick()` — один проход: читает курсор из `ctx.app_state`, вызывает `owner_inbox`, отправляет уведомления через `ctx.notifier.send_direct()`
- `start()` / `stop()` — управление задачей
- `kick()` — форсированный запуск следующего прохода

Курсор хранится в `ctx.app_state` под ключом `devlab_inbox_cursor`. При первом запуске (курсора нет) сохраняется курсор из ответа хаба, но уведомления не отправляются.

### jobs_view.py

Функции рендеринга списка заданий и карточек:

- `render_page(jobs, offset, total, now, counts, epics)` — HTML-страница списка с клавиатурой
- `render_card(job, offset, now, confirm_stop)` — карточка одного задания

### notify.py

Функции форматирования уведомлений:

- `compose_text(message, max_chars)` — текст уведомления из сообщения inbox
- `wants_notice(message)` — проверка, нужно ли уведомление
- `notice_keyboard(kind, job_id, epic_id)` — клавиатура для кнопок действий

## Изменения

**2026-12-13** (0.1.12): `/jobs` вернулся к виду прототипа sa-home-bot (`bot/devlab_jobs_view.py`):
id задания в строке — ссылка `tg-button` на карточку; в шапке счётчики 🟢🧪📌❓⏳; секция эпиков
на первой странице; в строке шаг, активное время, зависимость ⛓, роль и место в эпике; листание ⬅️➡️.
Карточка показывает основу, ветку, эпик, зависимости, токены, окно контекста, последний шаг и вопрос,
кнопки «📄 Задача» (файл task.md), «Остановить» с подтверждением, «Отпустить спать», «Продолжить».
Проект в строке списка не пишется, как и в прототипе: он есть в карточке.

**2026-12-10**: Список заданий, пагинация и карточка задания отправляются как rich-сообщение:
`handle_jobs` зовёт `message.answer_rich(rich_message=, reply_markup=)`, `handle_dj_p` и `handle_dj_c`
— `sa_home_telegram.ui.redraw_rich(callback, rich, markup)`. Раньше `rich_msg.html` уходил в обычный
`message.answer`/`edit_text`, и Telegram отвечал `Unsupported start tag "p"`. Текстовый аргумент и
`parse_mode` в этих трёх путях больше не передаются; ответ «Заданий нет.» и `handle_dl_callback`
не тронуты. Тесты: `tests/unit/test_devlab_bot_rich.py`, `tests/unit/test_devlab_bot_integration.py`.

**2026-12-08**: Перевод бота на реальные API sa_home_telegram:
- Хендлеры используют `ctx.node_link.command(action, args, dst=Address(...), timeout=...)` вместо несуществующего `ctx.hub.owner_jobs()`
- `DevlabNotifier` использует `ctx.app_state.get/set` вместо `store.get_state/set_state`
- Отправка уведомлений через `ctx.notifier.send_direct(chat_id, text, reply_markup=, dedup_key=)`
- Адрес хаба берётся из `ctx.sections["devlab_notify"].hub_node`
- Время берётся из `datetime.now(UTC)` вместо `ctx.now`
- Тесты переписаны на фейки с реальными сигнатурами API
