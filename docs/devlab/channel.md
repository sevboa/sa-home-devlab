# Канал событий `sa_home_devlab.channel` (`claude/channel`)

Модуль `src/sa_home_devlab/channel.py` реализует stdio MCP-сервер с экспериментальной способностью `claude/channel` (требуется опциональный extra `[mcp]`), который подключается к Proto-шине узла `sa-home-node`, фильтрует события `devlab_job` по идентификатору сессии и уровню детализации и доставляет их в активную сессию Claude Code уведомлениями `notifications/claude/channel`.

## Архитектура

```mermaid
flowchart LR
    HUB["devlab_hub (QueueEvents.emit_job)"] -->|"Proto broadcast: devlab_job"| BUS["Шина узла sa-home-node (node.sock)"]
    BUS -->|"ProtoClient (_bus_loop, reconnect 5s)"| MCP["ChannelMcpServer (stdio MCP)"]
    MCP -->|"on_event (session + detail)"| FILTER["ChannelServer"]
    FILTER -->|"buffer <= 50 / notify"| CC["Claude Code (notifications/claude/channel)"]
    CC -->|"tools/call: devlab_set_detail"| MCP
```

- **`ChannelMcpServer`:** оборачивает `mcp.server.lowlevel.Server("devlab-channel")` поверх `stdio_server()`.
  - Объявляет `CHANNEL_CAPABILITIES = {"claude/channel": {}}` при инициализации и в обработчике `server/discover`.
  - Предоставляет инструмент `devlab_set_detail(level: "low" | "high")`.
  - В методе `run()` запускает фоновую задачу `_bus_loop(endpoint, token)`, которая подключается к **сокету шины ноды** через `ProtoClient` (`connect` → `hello` → `join`), а при разрыве переподключается через `RECONNECT_DELAY_S = 5.0` с.
  - Из конверта шины `{"event": "devlab_job", "data": {...}}` метод `_on_bus_event` копирует `data`, добавляет `data["type"] = event_type` и передаёт в `ChannelServer.on_event`.
  - Если события поступили до установления MCP-соединения (`self._connection is None`), они складываются в ограниченный буфер `deque(maxlen=MAX_QUEUE)` (`MAX_QUEUE = 50`) и отправляются методом `_flush_queue()` сразу после первого вызова `tools/list` или `tools/call`.
  - Каждое прошедшее фильтр событие отправляется JSON-RPC уведомлением `notifications/claude/channel` с параметрами `{"content": "<строка>", "meta": {"job_id": ..., "kind": ..., "level": ...}}`.
- **`ChannelServer`:** чистый фильтр и форматировщик событий (`on_event`, `set_detail`, `_format_event`).

## Привязка сессии и фильтрация

### Как сессия попадает в события

Хаб (`hub/mcp_http.py`) читает HTTP-заголовок `X-Devlab-Session` из запросов MCP и передаёт его в `Context.session`:

- `devlab_submit` (`agent`) и `devlab_ask` (`ask`) сохраняют непустую сессию в `job.params["session"]`;
- задания внутри эпика (`HubEpics._enqueue`) и тестовые задания (`devlab_test`) поле `session` **не получают**.

При публикации события `QueueEvents.emit_job` (`hub/queue_events.py`) определяет эпик через `HubWatch.epic_of_job` (включая финальное тестовое задание эпика), кладёт `job.params.get("session", "")` в поле `session` и вычисляет уровень `level`:

- **`low`:** `question`, `stalled`, `limit_warning`, `executor_offline`, `epic_waiting`, `failed`, `stopped`, `done` для одиночного задания (вне эпика), а для эпика — `test_done` зелёного финального прогона, после которого эпик перешёл в `done` (`_epic_done`);
- **`high`:** все остальные (`started`, `step_done`, `done` задач внутри эпика, прочие `test_done` и т. п.).

### Правила отбора в `ChannelServer.on_event`

Событие пропускается только при выполнении **всех** условий:

1. Поле `type` отсутствует либо равно `"devlab_job"`.
2. Присутствуют обязательные поля `job_id` и `kind`.
3. **Строгое совпадение сессии:** `event.get("session") == self.session`. События без совпадающего `session` (включая события эпиков и `devlab_test`, у которых `session == ""`, если `DEVLAB_SESSION` непустой) отбрасываются.
4. **Уровень детализации (`DEVLAB_DETAIL`):** при `low` пропускаются только события с `level == "low"`; при `high` пропускаются оба уровня (`low` и `high`).

### Формат доставляемой строки (`content`)

```text
devlab_job job_id=<id> kind=<kind> project=<project> epic=<epic> profile=<profile> text=<text> session=<session> level=<level>
```

Поле `text` обрезается на хабе до 300 символов.

## Инструмент `devlab_set_detail`

Меняет уровень детализации канала на лету без перезапуска процесса:

- Параметр: `level` — `"low"` или `"high"`.
- При недопустимом значении `ChannelServer.set_detail` поднимает `ValueError`, а MCP возвращает `is_error=True`.

## Переменные окружения и настройка `.mcp.json`

Запуск:

```bash
python -m sa_home_devlab.channel
```

Переменные окружения:

| Переменная | Обязательность | Описание |
|---|---|---|
| `DEVLAB_SESSION` | да | Идентификатор сессии (должен совпадать с заголовком `X-Devlab-Session` на HTTP MCP-сервере `devlab`) |
| `DEVLAB_DETAIL` | нет | Начальный уровень: `low` (по умолчанию) или `high` |
| `DEVLAB_NODE_ENDPOINT` | нет | Endpoint шины ноды (абсолютный путь к Unix-сокету или TCP endpoint). Если не задан, резолвится из `[node].socket` в `./config.toml` или `~/.config/sa-home-devlab/config.toml` |
| `DEVLAB_NODE_TOKEN` | нет | Токен авторизации на шине ноды (если не задан, берётся `[swarm].token` из того же `config.toml`) |

Пример `.mcp.json` (все пути абсолютные, без `~`):

```json
{
  "mcpServers": {
    "devlab": {
      "type": "http",
      "url": "http://<hub-host>:8720/mcp",
      "headers": {
        "Authorization": "Bearer <token>",
        "X-Devlab-Session": "your-session-id"
      }
    },
    "devlab-events": {
      "command": "/path/to/venv/bin/python",
      "args": ["-m", "sa_home_devlab.channel"],
      "env": {
        "DEVLAB_SESSION": "your-session-id",
        "DEVLAB_DETAIL": "low",
        "DEVLAB_NODE_ENDPOINT": "/path/to/node/data/node.sock"
      }
    }
  }
}
```

Запуск Claude Code с подключением канала:

```bash
claude --dangerously-load-development-channels server:devlab-events
```
