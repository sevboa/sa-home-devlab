# Шлюз моделей `devlab_models`

Служба `devlab_models` (`src/sa_home_devlab/models/app.py:run_models`) предоставляет исполнителям унифицированный OpenAI-совместимый HTTP-шлюз, скрывает API-ключи и прокси провайдеров, ведёт учёт токенов/стоимости/квот (RPM, RPD, общая квота между шлюзами) и координирует ресурсы хоста с соседним локальным LLM-сервисом.

## Архитектура и модули (`src/sa_home_devlab/models/`)

| Модуль | Классы и функции | Назначение |
|---|---|---|
| `app.py` | `run_models`, `heartbeat_loop`, `provider_quota_loop` | Сборка бэкендов, запуск HTTP-сервера, фоновые циклы heartbeat (каждые 30 с) и опроса квот провайдера (каждый час) |
| `gateway.py` | `Gateway`, `UsageSniffer`, `trim_reasoning` | HTTP-маршруты, middleware аутентификации, проверка RPD/RPM, проксирование SSE/JSON, перехват `usage` и обрезка `reasoning` |
| `backends.py` | `ModelBackend`, `HttpBackend`, `OpenAiBackend`, `BACKENDS`, `build_backend` | Взаимодействие с upstream-провайдерами и опрос `GET /key` (`provider_quota`) |
| `hubclient.py` | `HubClient`, `HubUnavailableError` | Наследник `HubHttp`: heartbeat на хаб и кэшированная интроспекция токенов исполнителей (`POST /api/introspect`) |
| `ledger.py` | `Ledger`, `today` | SQLite-журнал `<data_dir>/ledger.sqlite` (таблица `usage` по ключу `(day, model, job)`) |
| `limits.py` | `RateWindow` | Скользящее 60-секундное окно ограничения RPM на модель |
| `neighbor.py` | `NeighborGate`, `NeverFrozen`, `follow_llm`, `start_following`, `stop_following` | Подписка на события соседнего LLM-сервиса по `ProtoClient` и управление заморозкой/ночным режимом |
| `slice.py` | `SliceControl` | Управление user-слайсом systemd `sa-home-devlab.slice` (`freeze`, `thaw`, runtime `CPUWeight`) |

## HTTP API и авторизация

| Метод и путь | Доступ | Описание |
|---|---|---|
| `GET /health` | публичный | Возвращает `{"ok": true}` |
| `GET /v1/models` | `executor` | Список сконфигурированных на этом шлюзе алиасов моделей в формате OpenAI (`object: "list"`) |
| `POST /v1/chat/completions` | `executor` | Проксирование запроса в бэкенд (поддерживаются потоковый `stream: true` и обычный JSON); необязательный заголовок `X-Devlab-Job` записывается в `ledger.sqlite` для учёта расхода по заданиям |

### Проверка токенов через хаб (`Gateway._auth`, `HubClient.introspect`)

Шлюз не хранит базу токенов исполнителей. Для каждого запроса (кроме `/health`):

1. Извлекается `Authorization: Bearer <token>`.
2. `HubClient.introspect(token, request.remote)` ищет `(sha256(token), ip)` в локальном кэше с TTL `INTROSPECT_TTL_S = 120` с.
3. При промахе кэша шлюз делает `POST /api/introspect` на хаб (авторизуясь собственным токеном роли `gateway`), где хаб проверяет активность токена, роль `executor` и принадлежность `address` этому узлу роя.
4. Неизвестный токен или чужой IP (`404` от хаба) кэшируются как `None` и дают `401 Unauthorized`; иная роль — `403 Forbidden`; недоступность хаба — `503 Service Unavailable`.

## Бэкенды (`models/backends.py`)

### `OpenAiBackend` (`kind = "openai"`)

- Отправляет запрос на `<base_url>/chat/completions` с таймаутами `sock_connect = 15` с (`UPSTREAM_CONNECT_S`) и `sock_read = spec.read_timeout_s` (по умолчанию `300` с), с опциональным HTTP-прокси `spec.proxy`.
- Сборка тела запроса:
  ```python
  body = {
      **spec.params,
      **{k: v for k, v in payload.items() if k not in {"models", "route"}},
      **spec.override,
      "model": spec.model,
  }
  ```
  Поля маршрутизации провайдера (`models`, `route`) из клиентского запроса отбрасываются, а `spec.override` имеет наивысший приоритет.
- Если `spec.report_cost = true`, в тело добавляется `"usage": {"include": true}`.
- При `stream = true` шлюз автоматически включает `stream_options.include_usage = true`, чтобы `UsageSniffer` мог считать токены и стоимость из последнего SSE-события.
- При `spec.provider_quota = true` фоновый цикл `provider_quota_loop` раз в час (`3600` с) запрашивает `GET <base_url>/key` (формат OpenRouter: `data.free_model_daily_requests.{remaining, limit}`) и публикует `provider_left` / `provider_limit` в heartbeat хабу.

### Статус `kind = "llamacpp"`

> **Важно:** схема конфигурации `DevlabModelConfig` (`config.py`) принимает `kind = "llamacpp"` (применяя `LLAMACPP_DEFAULTS` и требуя поле `gguf`), а `models/app.py` при наличии таких записей подключает `NeighborGate` к `neighbor_socket` (fallback `./data/llm.sock`). Однако в текущей версии в реестре `models/backends.py:BACKENDS` зарегистрирован **только** `OpenAiBackend` (`kind = "openai"`). Локальный бэкенд `llamacpp` в `backends.py` ещё не реализован; локальные серверы подключаются как OpenAI-совместимые эндпоинты с `kind = "openai"` и `remote = false`.

## Лимиты, учёт расхода и обрезка рассуждений

- **RPM (`RateWindow`):** при `spec.rpm > 0` держит очередь меток времени за последние 60 с; при заполнении окна запрос асинхронно ждёт освобождения слота (не возвращая ошибку).
- **RPD и SQLite `Ledger`:** перед отправкой запроса проверяется `used_today(model) >= spec.rpd` → при исчерпании возвращается `HTTP 429`. Запрос фиксируется в `<data_dir>/ledger.sqlite` (`requests = 1`) до вызова upstream, а токены и стоимость дописываются в блоке `finally` после завершения ответа/потока (`UsageSniffer` читает `prompt_tokens`, `completion_tokens`, `cost`; при отсутствии `cost` рассчитывает стоимость по `price_in_per_m` / `price_out_per_m`).
- **Общая суточная квота между шлюзами (`shared_key = true`):**
  1. Каждые 30 с (`HEARTBEAT_INTERVAL_S = HEARTBEAT_FRESH_S / 4`) шлюз шлёт на хаб `POST /api/heartbeat` со списком моделей, паспортами (`prompt_set`, `family`, `include_setting`, `use_prompt_style`, `call_adapter`), `limits` (`rpd_left`, `provider_left`) и собственным счётчиком `used_today` за текущий UTC-день.
  2. Хаб суммирует `used_today` всех **остальных** шлюзов за ту же дату (`HubStore.shared_used`) и возвращает `shared_used` в ответе на heartbeat.
  3. Для моделей с `shared_key = true` метод `Gateway.used_today()` складывает локальный счётчик `Ledger` и `shared_used`, синхронизируя общий суточный лимит ключа API между несколькими узлами.
- **Обрезка рассуждений (`keep_reasoning`):** если `spec.keep_reasoning` задан (`int >= 0`), функция `trim_reasoning` удаляет поля `REASONING_FIELDS` (`reasoning_content`, `reasoning`, `reasoning_details`) из всех сообщений `assistant`, кроме последних `keep_reasoning`, экономя контекстное окно провайдера.

## Координация с соседним сервисом (`NeighborGate` и `SliceControl`)

Чтобы фоновые локальные задачи мастерской не отбирали CPU у приоритетных интерактивных задач узла (подробнее о протоколе соседства: [neighbor.md](https://github.com/sevboa/sa-home-node/blob/main/docs/neighbor.md)):

- `NeighborGate` (`models/neighbor.py`) подключается к сокету соседнего LLM-сервиса через `ProtoClient` (переподключение каждые 5 с), на старте синхронизируется по `get_state()` (`cpu_tasks`, `night`) и обрабатывает события:
  - `llm_cpu_task_started` (`task_id`) → переводит шлюз/исполнитель в состояние `frozen`, вызывая `freeze()`;
  - `llm_cpu_task_finished` (`task_id`) → когда множество активных задач пустеет, вызывает `thaw()`;
  - `llm_night_mode` (`night`) → вызывает `on_night(night)`.
- **Страховка от вечной заморозки:** при заморозке запускается таймер `freeze_max_s` (по умолчанию `300` с); если событие завершения не пришло или связь с сокетом оборвалась (`disconnected`), выполняется автоматическая разморозка.
- **`SliceControl` (`models/slice.py`):** транслирует команды `NeighborGate` в `systemctl --user` над слайсом `sa-home-devlab.slice`:
  - `freeze()` / `thaw()` → `systemctl --user freeze|thaw sa-home-devlab.slice`;
  - `set_night(night)` → `systemctl --user set-property --runtime sa-home-devlab.slice CPUWeight=<10 днём | 100 ночью>`.
- В исполнителе `devlab` тот же `NeighborGate` подключается к `WrapperClient.pause` / `unpause` и паузит Podman-контейнеры (а `WrapperClient.exec` вычитает время `frozen_total()` из таймаута команды).
