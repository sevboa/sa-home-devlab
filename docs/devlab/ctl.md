# nodectl devlab: wait и watch

## 2026-12-29: wait видит стоп-кран и близость к лимиту

Вопрос в `waiting_owner` с `crane: true` в статусе даёт `"event": "crane"` (`snapshot.wait_event_line`),
detail — текст вопроса; без поля `crane` — как раньше, `question`. Поле `near_limit` (`hub/mcp_views.py`,
`limit_watch.near` — ресурсы, где израсходовано 70 % лимита отрезка) даёт событие `limit`:
`snapshot.limit_activity_line` печатает `{"id", "status": "running", "event": "limit", "detail": "steps 42/60"}`,
несколько ресурсов через запятую. `round_event_lines` помнит уже показанные ресурсы задания
(`near_limit_seen`): предупреждение печатается при появлении нового ресурса; если он был уже в первом
круге (`successful_rounds == 1`), строка уходит в stderr один раз, ожидание идёт дальше — как у `stalled`.
У терминального статуса `near_limit_seen` задания сбрасывается.

## 2026-12-29: wait видит зависшее задание

`snapshot.call_status` вызывает `devlab_status` с `peek=True`, так что опрос `wait` не помечает
ответ последним для клиента (`hub/poll_memory`). `snapshot.wait_command` дополнительно смотрит на поле `activity`:
события круга собирает `snapshot.round_event_lines` — все задания круга печатаются в stdout сразу
(`snapshot.wait_event_line` по терминальному статусу, `snapshot.stalled_activity_line` для `stalled`
в виде `{"id", "status", "event": "stalled", "detail": "no steps for N min"}`, N = `idle_s // 60`).
`stalled` в первом успешном круге (`successful_rounds == 1`) уходит в stderr один раз, ожидание идёт
дальше; повтор того же задания печатается в stdout и выходит с кодом 0; после смены активности
(`working` и др.) задание считается заново. Прочие активности и отсутствие `activity` — как раньше,
по статусу. При тайм-ауте строка статуса печатается на каждое задание из списка, включая уже
показанные `stalled`.

## 2026-12-27: wait ждёт несколько заданий, watch живёт до --timeout

`snapshot.wait_command(settings, job_ids, ...)` опрашивает `devlab_status` по всем перечисленным id в каждом
круге и выходит на первом событии: печатает `wait_event_line` по каждому событию круга
(`{"id", "status", "event", "detail"}`, detail — текст вопроса для waiting_owner и причина для failed/stopped, обрезанный до
`WAIT_DETAIL_CHARS` = 300 знаков;
у test-задания остаётся `result`). Повторы id убираются, неизвестный id даёт ошибку сразу с его именем,
тайм-аут — код 124 со строкой статуса на каждое задание. `ctl._run` передаёт `args.devlab_names` целиком.

`snapshot.watch_command` теперь один цикл опроса `devlab_inbox` (по каждому заданию свой `job_id` в
`watch_query`, без id — весь ящик), печатает непрочитанные события по мере появления и выходит с кодом 0
только по `--timeout` (`clock() > deadline`); пауза между кругами — `min(--interval, остаток --timeout)`.
Ящик листается по `WATCH_PAGE` сообщений подряд, пока приходит полная страница, и `--timeout` проверяется
между страницами. Без id напечатанное помечается прочитанным `devlab_ack` (`upto` — последний напечатанный
`seq`), с id — нет. Повторы id в списке заданий убираются и в watch. Хаб недоступен 3 раза подряд — код 1.
