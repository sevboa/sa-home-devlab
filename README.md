# sa-home-devlab

Мастерская агентов-разработчиков как плагин [sa-home-node](https://github.com/sevboa/sa-home-node):
хаб заданий с MCP-входом и git, шлюз моделей и исполнитель, который запускает агентов в Podman.

## Устройство
- `src/sa_home_devlab/` — пакет плагина, точка входа `devlab` в группе `sa_home_node.plugins`.
- `docs/` — описание модулей.

Промпты агентов, каталог моделей и правила проектов приходят из контента ноды, в пакете их нет.

## Лицензия
PolyForm Noncommercial 1.0.0, см. [LICENSE](LICENSE).
