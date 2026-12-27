# Модуль исполнителя devlab

**Дата:** 2026-12-08

Создан модуль исполнителя `sa_home_devlab.executor` для работы с хабом devlab.

## Созданные файлы

### `src/sa_home_devlab/executor/park.py`
Режим парковки исполнителя. Dataclass `ParkMode` с полем `active`.

### `src/sa_home_devlab/executor/busy.py`
Отслеживание занятости исполнителя. Класс `BusyTracker` управляет:
- Запущенными заданиями (`started`, `finished`)
- Заданиями в ожидании владельца (`waiting_owner`, `released`)
- Очередью заданий (`set_queued`)
- Состоянием парковки (`set_parked`)
- Методы `busy()` и `working()` возвращают состояние исполнителя

### `src/sa_home_devlab/executor/hub.py`
Клиент хаба devlab. Класс `ExecutorHub` наследуется от `HubHttp` и добавляет:
- Отложенное создание сессии (для тестов без event loop)
- Методы `poll`, `claim`, `post`, `heartbeat`, `catalog`
- Возвращает объекты `Job` и `Message` вместо словарей

### `src/sa_home_devlab/hub/queue.py`
Dataclasses для заданий и сообщений:
- `Job`: id, kind, project, model, base_branch, params, cost_usd, tokens
- `Message`: job_id, kind, payload

### `src/sa_home_devlab/executor/service.py`
Сервис исполнителя для регистрации в proto. Класс `ExecutorService`:
- `describe()`: возвращает описание сервиса с действием "park"
- `get_state()`: возвращает состояние (busy, jobs, waiting, outbox)
- `run_command()`: выполняет команды (park)

### `src/sa_home_devlab/executor/routing.py`
Маршрутизация по шлюзам моделей:
- `CatalogEntry`: запись каталога моделей с ценами и лимитами
- `ModelCatalog`: кэш каталога моделей с TTL
- `GatewayModels`: фабрика моделей для заданий

### `src/sa_home_devlab/executor/sweep.py`
Уборка осиротевших рабочих копий:
- `sweep_orphans()`: асинхронная функция очистки старых заданий
- Удаляет директории из `work_dir/jobs/` кроме актуальных

### `src/sa_home_devlab/executor/report.py`
Разбор результатов тестов:
- `build_report()`: парсит текст или JUnit XML
- `tail_of()`: обрезает вывод до 4KB
- Возвращает `Report` с summary и failures

### `src/sa_home_devlab/executor/worker.py`
Рабочие циклы исполнителя:
- `WorkerSettings`: настройки воркера
- `WorkerLoops`: базовый класс с heartbeat, poll, claim циклами
- `TestWorker`: воркер для заданий типа test

### `src/sa_home_devlab/executor/agent_worker.py`
Воркер для заданий типа agent:
- `AgentSettings`: настройки agent воркера
- `AgentWorker`: управление agent заданиями; делегирует сотрудникам ниже

### Сотрудники `AgentWorker`
- `src/sa_home_devlab/executor/agent_state.py`: модели состояния (`ParkedEntry`, `AgentState`,
  `OutboxItem`, `Outbox`), `JobRun`, `SlotRegistry`, `AgentStateStore` (файлы состояния и исходящих),
  `SpendBook` (расход и фазы заданий)
- `src/sa_home_devlab/executor/agent_hub_link.py`: `AgentHubLink` (`send`, `drain`, `poll_once`,
  выгрузка журнала шагов)
- `src/sa_home_devlab/executor/agent_job_setup.py`: подготовка задания (профиль, роль, лимиты,
  проверка модели, правила, дифф ревью, зеркало и репозиторий)
- `src/sa_home_devlab/executor/agent_finish.py`: `JobFinisher` (завершение, парковка, отказ,
  повторы)

## Тесты

Все тесты в `tests/unit/test_devlab_executor.py` проходят (51 тест).
