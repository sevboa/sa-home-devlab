# Адрес служб devlab

Службы `devlab_hub` и `devlab_models` слушают адрес, который выбирается при старте:

- `bind_host` — адрес задан явно, он и используется;
- `address_command` — если `bind_host` пуст, служба запускает эту команду (список аргументов) и берёт первое слово первой непустой строки её вывода.

Если адрес не задан ни так, ни так, команда завершилась с ошибкой или ничего не вывела, служба не стартует и пишет причину.

```toml
[devlab_hub]
address_command = ["my-address-tool", "--ipv4"]

[devlab_models]
bind_host = "10.0.0.5"
```

## Тишина видеокарты

### 2026-12-10

Тишина GPU живёт в таблице `state` базы хаба (`hub/store.py`, `HubStore.get_state`,
`HubStore.update_state`), ключ `gpu_silence` (`silence.py`, `GPU_SILENCE_KEY`), а не в памяти
процесса: `hub/app.py`, `run_hub` даёт `SilenceService(store)` и будильнику, и HTTP-приложению.
Значение — JSON `SilenceState` (`until`, `started_at`, `set_by`); `until: null` — тишина без срока,
пустая запись — тишины нет. Просроченную тишину `SilenceService.load` не отдаёт, так что рестарт
не оживляет её и не снимает.

Включение и снятие:

- HTTP, роль `client`: `GET api/silence` — `{silence: null}` или `{silence: {until}}`,
  `POST api/silence` с `{minutes}` либо `{off: true}` (`hub/http.py`, `show_silence`,
  `set_silence`, путь `protocol.HTTP_SILENCE_PATH`);
- действие роя `silence` с параметрами `minutes`/`off` (`hub/service.py`, `SILENCE_ACTION`,
  `HubService._silence`).

Срок проверяет `silence.silence_period` (от 1 минуты, иначе `HubError`), наружу отдают
`silence.silence_view`. При тишине исполнитель в `claim` (`hub/executor_api.py`) и в heartbeat
не получает работу для локальных моделей; облачные модели при тишине выдаются как раньше.
Исполнитель снимает в strata только свою тишину: `executor/silence_relay.py`, `SilenceRelay.push`
при `null` читает `/v1/switch/status` и оставляет чужую (ручную) тишину strata.
