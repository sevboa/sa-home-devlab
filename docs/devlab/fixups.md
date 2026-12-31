# Фиксапы хоста и sudo-обёртка `devlab`

Модуль `src/sa_home_devlab/fixups/devlab.py` предоставляет системные фиксапы для команды `sa-home-node fix` (общий механизм описан в [fixups.md](https://github.com/sevboa/sa-home-node/blob/main/docs/fixups.md)). Функция `devlab_fixups(settings)` возвращает 7 фиксапов, если узел имеет роль `devlab` или `devlab_models` в `settings.node.assignments`; на остальных узлах возвращается пустой список.

Модуль `src/sa_home_devlab/fixups/privileged.py` реэкспортирует привилегированные помощники из `sa_home_node.fixups.privileged` (`run_sudo`, `install_root_file`, `install_sudoers_snippet`, `install_package`, `find_executable`, `file_matches`, `path_exists`, `read_text_if_exists`, `unit_is_active`).

## Перечень фиксапов (`devlab_fixups`)

| Порядок | ID фиксапа | Фабрика / объект | Что проверяет и применяет |
|---|---|---|---|
| 1 | `install-podman` | `INSTALL_PODMAN` | Проверяет наличие `podman` и `newuidmap` в `PATH`; при отсутствии устанавливает пакеты `podman`, `uidmap`, `passt` через системный пакетный менеджер |
| 2 | `devlab-user` | `make_devlab_user_fixup` | Проверяет `getent passwd <user>`; создаёт `<devlab.root>` (`0755`) и системного пользователя `<user>` (`--system --user-group --create-home --home-dir <root>/home --shell /usr/sbin/nologin`) |
| 3 | `devlab-subids` | `make_devlab_subids_fixup` | Проверяет наличие `<user>` в `/etc/subuid` и `/etc/subgid`; выделяет свободный диапазон из `SUBID_COUNT = 65536` ID (начиная не ниже `SUBID_FIRST = 100000`) через `usermod --add-subuids/--add-subgids` |
| 4 | `devlab-linger` | `make_devlab_linger_fixup` | Проверяет `/var/lib/systemd/linger/<user>`; включает `loginctl enable-linger <user>`, чтобы rootless-контейнеры и user-менеджер работали без интерактивного входа |
| 5 | `devlab-cpu-weight` | `make_devlab_cpu_weight_fixup` | Устанавливает drop-in `/etc/systemd/system/user-<uid>.slice.d/50-sa-home-devlab.conf` с `[Slice]\nCPUWeight=10` (`DEVLAB_SLICE_CPU_WEIGHT`) и выполняет `systemctl daemon-reload`, чтобы контейнеры уступали CPU приоритетным задачам узла |
| 6 | `devlab-delegate` | `make_devlab_delegate_fixup` | Устанавливает `/etc/systemd/system/user@<uid>.service.d/50-sa-home-devlab-delegate.conf` с `[Service]\nDelegate=cpu cpuset io memory pids`, перезапускает `user@<uid>.service` и проверяет появление `cpuset` в `/sys/fs/cgroup/user.slice/user-<uid>.slice/user@<uid>.service/cgroup.controllers` |
| 7 | `devlab-sudoers` | `make_devlab_sudoers_fixup` | Устанавливает скрипт `/usr/local/libexec/sa-home-devlab` (`0755`) и сниппет `/etc/sudoers.d/50-sa-home-devlab` вида `<текущий_пользователь> ALL=(<devlab.user>) NOPASSWD: /usr/local/libexec/sa-home-devlab *` |

> Фиксап `devlab-delegate` перезапускает `user@<uid>.service`, что останавливает работающие контейнеры пользователя `devlab`. Запускайте `sa-home-node fix` при остановленном или запаркованном исполнителе.

## Модель безопасности `/usr/local/libexec/sa-home-devlab`

Исполнитель `devlab` работает под пользователем службы роя и **не имеет** произвольного `sudo` от имени `devlab`: sudoers разрешает запуск исключительно скрипта `/usr/local/libexec/sa-home-devlab`.

Скрипт генерируется функцией `devlab_wrapper_content(settings)` со следующими инвариантами:

- `set -eu`, `umask 077`, фиксированные `HOME=<devlab.root>/home`, `XDG_RUNTIME_DIR="/run/user/$(id -u)"`, `WORK="$HOME/work"`.
- Все параметры проверяются встроенными валидаторами до передачи в `podman` / `rm` / `tar` (при нарушении — выход с кодом `2`):
  - `name`: только `[a-z0-9-]+`, не пустое, не начинается с `-` (защищает от path traversal и инъекции флагов);
  - `number`: только `[0-9.]+`;
  - `cpuset`: начинается с цифры, содержит только `[0-9,-]`;
  - `filename`: не `.` и не `..`, только `[A-Za-z0-9._-]+`;
  - `size`: только `[0-9kmg]+`.
- Все имена контейнеров принудительно имеют префикс `devlab-`, все образы — префикс `devlab/`, все контейнеры создаются с `--network none`, `--pids-limit 4096` и единственным bind-монтированием `"$WORK/$1:/work"`.

### Все 18 подкоманд обёртки

| Подкоманда | Аргументы | Действие |
|---|---|---|
| `sync-in` | `<name>` (tar на `stdin`) | Удаляет `$WORK/<name>`, создаёт каталог и распаковывает tar (`--no-same-owner`) |
| `refresh` | `<name>` (tar на `stdin`) | Очищает содержимое `$WORK/<name>` (`find -mindepth 1 -delete`) и распаковывает обновлённый tar |
| `sync-out` | `<name> [filename]` | Упаковывает весь `$WORK/<name>` или один файл `<filename>` в tar на `stdout` |
| `clean` | `<name>` | Удаляет `$WORK/<name>.containerfile` и `$WORK/<name>` |
| `build` | `<name> <tag>` (`Containerfile` на `stdin`) | Пишет временный `$WORK/<name>.containerfile`, собирает `podman build --tag devlab/<tag>`, удаляет файл |
| `create` | `<name> <tag> <cpus> <memory> [cpuset]` | Запускает фоновый контейнер `devlab-<name>` (`--network none`, `--pids-limit 4096`, `sleep infinity`) |
| `start` | `<name>` | Запускает остановленный контейнер `podman start devlab-<name>` |
| `stop` | `<name>` | Останавливает контейнер `podman stop --time 5 devlab-<name>` |
| `rm` | `<name>` | Принудительно удаляет контейнер `podman rm --force devlab-<name>` |
| `pause` | `[name]` | Ставит на паузу контейнер `devlab-<name>` или все `running`-контейнеры с фильтром `name=devlab-` |
| `unpause` | `[name]` | Снимает паузу с контейнера `devlab-<name>` или всех `paused`-контейнеров `devlab-*` |
| `interrupt` | `<name>` | Выполняет внутри `devlab-<name>` последовательность `kill -TERM -1; sleep 2; kill -KILL -1` |
| `exec` | `<name> <limit> <cmd...>` | Запускает `podman exec devlab-<name> timeout <limit> sh -c "$*"` |
| `session` | `<name> <cmd...>` | Запускает интерактивную сессию `podman exec -i devlab-<name> sh -c "$*"` (для `PipeSession`) |
| `ps` | — | Возвращает JSON списка всех контейнеров `devlab-*` (`podman ps --all --format json`) |
| `images` | — | Возвращает JSON списка образов `devlab/*` (`podman images --format json`) |
| `prune` | — | Удаляет висячие образы (`podman image prune --force`) |
| `sweep` | `[keep_name...]` | Удаляет все контейнеры `devlab-*` и каталоги/Containerfile в `$WORK/`, не входящие в список `keep_name`, затем выполняет `podman image prune --force` |
