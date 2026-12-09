# Фиксапы devlab

## devlab.py

Модуль `src/sa_home_devlab/fixups/devlab.py` содержит фиксапы для подготовки машины исполнителя devlab.

### Основные функции

- `devlab_fixups(settings)` — возвращает список фиксапов для настройки окружения devlab
- `make_devlab_user_fixup(settings)` — создаёт системного пользователя devlab
- `make_devlab_subids_fixup(settings)` — выдаёт диапазоны subuid/subgid для rootless podman
- `make_devlab_linger_fixup(settings)` — включает linger для пользователя devlab
- `make_devlab_cpu_weight_fixup(settings)` — настраивает вес CPU для user-слайса
- `make_devlab_delegate_fixup(settings)` — делегирует cgroup-контроллеры менеджеру user@
- `make_devlab_sudoers_fixup(settings)` — устанавливает обёртку и sudoers сниппет

### Константы

- `DEVLAB_WRAPPER_PATH` — путь к обёртке `/usr/local/libexec/sa-home-devlab`
- `DEVLAB_SUDOERS_FILE` — имя файла sudoers `50-sa-home-devlab`
- `SUBID_FIRST` — первый свободный subuid (100000)
- `SUBID_COUNT` — количество subuid на пользователя (65536)

### Зависимости

Фиксапы используют помощники из `sa_home_node.fixups.privileged`:
- `run_sudo` — выполнение команд с правами sudo
- `install_root_file` — установка файлов от имени root
- `install_sudoers_snippet` — установка sudoers сниппетов
- `file_matches` — проверка содержания файла
- `path_exists` — проверка существования пути
- `unit_is_active` — проверка активности systemd юнита

### Тестирование

Тесты находятся в `tests/unit/test_devlab_fixups.py` и используют `FakeRoot` из `tests/unit/support/fixups_world.py` для имитации системных команд.

### Изменения

**2026-12-07**: Модуль создан для подготовки машины исполнителя devlab. Фиксапы настраивают пользователя, subuid/subgid, linger, вес CPU, делегирование cgroup и sudoers для запуска контейнеров podman.
