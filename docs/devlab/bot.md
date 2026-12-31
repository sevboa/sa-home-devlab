# Telegram-интеграция (`bot`)

Пакет `src/sa_home_devlab/bot/` подключает мастерскую `devlab` к Telegram-боту [sa-home-telegram](https://github.com/sevboa/sa-home-telegram/blob/main/docs/bot.md) через опциональный extra `[bot]` и точку входа `PLUGIN.bot = "sa_home_devlab.bot.spec:BOT"`.

## Компоненты пакета

| Модуль | Назначение |
|---|---|
| `spec.py` | Спецификация `BOT` (`BotSpec`): команда `/jobs`, роутер `"devlab"` (`order = 50`), маршруты аварийных событий шины (`event_routes`) и хуки жизненного цикла `_on_start` / `_on_stop` |
| `hub_call.py` | Адресация и вызов хаба по Proto-шине (`hub_address`, `call_hub`, таймаут `CALL_TIMEOUT_S = 15.0`) |
| `handlers.py` | Обработчики `/jobs`, callback-кнопок списка/карточки `dj:*` и кнопок уведомлений `dl:*` |
| `notifier.py` | Фоновый опросник `DevlabNotifier` (`POLL_S = 30` с, курсор `devlab_inbox_cursor` в `ctx.app_state`) |
| `notify.py` | Фильтр `wants_notice`, форматирование уведомлений `compose_text` / `facts_block`, клавиатуры `notice_keyboard` и рендер аварийных алертов `render_db_corrupt` / `render_git_corrupt` |
| `jobs_view.py` | HTML-рендеринг списка (`render_page`) и карточки задания (`render_card`) в формате `InputRichMessage` |
| `textfmt.py` | Вспомогательные функции форматирования (`clip`, `format_dhms`, `format_local`) |

## Связь с хабом (`bot/hub_call.py`)

Бот взаимодействует с `devlab_hub` исключительно через Proto-шину `ctx.node_link.command(...)`:

- Адрес хаба вычисляется в `hub_call.hub_address(ctx)` из секции **`ctx.sections["devlab_hub"].hub_node`** (если `hub_node` пуст — используется локальный узел `node=None`, `service="devlab_hub"`). Секция `devlab_notify` используется только для настройки `facts_max_chars`.
- Обёртка `handlers.ask_hub` перехватывает `ProtoError` и сетевые исключения (`HUB_UNREACHABLE_ERRORS`), возвращая `HubResult(reply, error)` для отображения владельцу в сообщении или alert-тосте без падения хендлера.

## Команда `/jobs` и интерактивные карточки (`handlers.py`, `jobs_view.py`)

- **`handle_jobs(message, ctx)`:** запрашивает `owner_jobs` (`offset=0`, `limit=20`) и отправляет rich-страницу через `message.answer_rich(rich_message=..., reply_markup=...)` (при пустом списке заданий и эпиков — текст `"Заданий нет."`).
- **`render_page`:** отображает шапку со счётчиками статусов (`🟢` выполняется, `🧪` фаза `finish_tests`, `📌` ожидание слота, `❓` ждёт владельца, `⏳` в очереди), секцию активных эпиков `🧩 Эпики` на первой странице и сгруппированный список заданий, где каждый `job_id` — кликабельная ссылка `<tg-button type="callback_data" style="link">` на карточку. При превышении лимита Telegram `TEXT_LIMIT = 4096` страница автоматически сокращается с `PAGE_SIZE = 20` до `SMALL_PAGE_SIZE = 10`.
- **`handle_jobs_callback(callback, ctx)`:** разбирает callback-данные с префиксом `dj:` и диспетчеризует по коду действия:
  - `dj:p:<offset>` → `show_page` (перерисовывает страницу через `sa_home_telegram.ui.redraw_rich`, корректируя `offset` через `clamp_offset`);
  - `dj:c:<job_id>:<offset>` → `show_card` (запрашивает `owner_job`, строит карточку через `render_card` и перерисовывает через `redraw_rich`);
  - `dj:t:<job_id>` → `send_task_file` (запрашивает `owner_task` и отправляет полный текст задачи документом `task-<job_id>.md` через `BufferedInputFile`);
  - `dj:s:<job_id>:<offset>` → `show_card(..., confirm_stop=True)` (показывает подтверждение остановки);
  - `dj:S:<job_id>:<offset>`, `dj:r:<job_id>:<offset>`, `dj:u:<job_id>:<offset>` → `post_from_card` (выполняет `owner_post` с видами `stop`, `release`, `resume` и обновляет карточку).
- **`handle_dl_callback(callback, ctx)`:** обрабатывает кнопки уведомлений `dl:<code>:<entity_id>` (`rel` → `release`, `stop` → подтверждение `stopc` → `stop`, `res` → `resume`, `epr` → `owner_epic_post(resume)`, `eps` → подтверждение `epsc` → `owner_epic_post(stop)`), после выполнения убирает клавиатуру сообщения.

## Фоновые уведомления и алерты целостности

### `DevlabNotifier` (`notifier.py`, `notify.py`)

Запускается в `_on_start(ctx)` (`DevlabNotifier(ctx=ctx)`) и останавливается в `_on_stop(ctx)`. Получатели определяются динамически по подпискам бота (`ctx.book.accepting(protocol.EVENT_OWNER_NOTICE)` — событие `devlab_notice`), а не по флагу всех владельцев: нужные чаты можно включать через `event_types` или исключать через `except_event_types`.

- Раз в `POLL_S = 30` с (или немедленно по `kick()`) читает курсор `devlab_inbox_cursor` из `ctx.app_state` и вызывает `owner_inbox`.
- При первом запуске (курсор отсутствует) передаёт `since = -1` и сохраняет возвращённый `cursor`, не отправляя исторические сообщения.
- Уведомления отправляются через `ctx.notifier.send_direct(subscription.chat_id, text, reply_markup=..., dedup_key=f"devlab:{seq}")` только если `wants_notice(message)` истинно:
  - тип задания `agent`;
  - вид сообщения — `question` (только пока статус задания `waiting_owner`), `done` или `failed`;
  - максимальная длина текстового блока управляется `devlab_notify.facts_max_chars` (по умолчанию `1500`).

### Аварийные маршруты шины (`spec.py:BOT.event_routes`)

Помимо опроса ящика, `BOT` подписывается на системные события шины ноды и рассылает их чатам, принимающим соответствующий тип события (`ctx.book.accepting(...)`, управляются через `event_types` / `except_event_types`):

- `protocol.EVENT_HUB_DB_CORRUPT` (`devlab_hub_db_corrupt`) → `_handle_db_corrupt` → `notify.render_db_corrupt(data)` (файл БД, ошибка, каталог снимков и команда восстановления, `dedup_key = "devlab-db-corrupt:<env.id>"`);
- `protocol.EVENT_HUB_GIT_CORRUPT` (`devlab_hub_git_corrupt`) → `_handle_git_corrupt` → `notify.render_git_corrupt(data)` (каталог `git_root` и список повреждённых bare-репозиториев, `dedup_key = "devlab-git-corrupt:<env.id>"`).
