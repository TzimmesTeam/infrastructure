# Zimmes · интеграционный стенд

Для запуска достаточно этой папки с Makefile. Нужны Docker с Compose v2 с поддержкой `--wait`, Make и curl от 7.71. Сборка приложений происходит в CI. Основная платформа стенда — Linux amd64.

## Запуск

```bash
make up
make ps
```

Команда скачивает пять проектных образов, поднимает PostgreSQL, JetStream, LocalStack и MinIO, применяет SQL и ждёт готовности [Control Plane](http://127.0.0.1:18081/readyz) и [Data Prep](http://127.0.0.1:18080/health/ready). Состояние Exited (0) у migrate и bucket-init означает успешное завершение инициализации.

Перед первым запуском образы должны быть опубликованы в GHCR. Для закрытых пакетов выполните `docker login ghcr.io` с учётной записью, которой доступно чтение пакетов. Ошибки denied и unauthorized требуют проверки доступа и наличия нужной версии. Стенд использует локальные пароли и публикует HTTP только на loopback.

| Команда | Что делает |
|---|---|
| `make check` | Скачивает генератор и проверяет 256 сделок по хешам Cashflow и PV. Требуется Python 3.10+ |
| `make logs` | Показывает логи до Ctrl+C |
| `make down` | Останавливает стенд и сохраняет тома |
| `make pull` | Скачивает все образы, включая генератор |
| `make config` | Проверяет Compose без запуска |
| `make package` | Создаёт архив для передачи стенда без кода сервисов, локальных секретов и результатов прогонов |

## Версии образов

По умолчанию используется `ghcr.io/tzimmesteam` и тег `latest`. Каждый стабильный выпуск `vX.Y.Z` обновляет также `latest`. Предварительные выпуски доступны по тегу версии. У приложений независимые версии. Для воспроизводимого запуска задайте теги согласованного набора в окружении. Для зеркала переопределите `ZIMMES_REGISTRY`, включая пространство имён без завершающего слеша.

| Образ | Репозиторий сборки | Переменная |
|---|---|---|
| control-plane | control-plane | CONTROL_PLANE_TAG |
| control-plane-curves | control-plane | CURVES_TAG |
| data-prep | data-prep | DATA_PREP_TAG |
| data-prep-event-bridge | data-prep | EVENT_BRIDGE_TAG |
| tzummes_team_calculation_worker | tzummes_team_calculation_worker, включая библиотеку PV | CASHFLOW_TAG |
| deals-generator | deals-generator | GENERATOR_TAG |

После скачивания можно использовать `make up PULL_POLICY=never` и `make check PULL_POLICY=never` с теми же тегами. Для сторонних компонентов используются стандартные публичные образы. Для изменения портов экспортируйте `BASELINE_CP_PORT` и `BASELINE_PREP_PORT` перед запуском и проверкой.

## Миграции и конфигурация

[Мигратор](devops/apps/migrate.sh) сначала применяет [Control Plane](migrations/control-plane/), затем [результаты воркера](migrations/worker/). Имена уже применённых версий сохраняются в `public.zimmes_schema_migrations`. Добавляйте новые SQL-файлы со следующим номером в соответствующий каталог. Перед изменением схемы существующего стенда сохраните резервную копию БД.

Конфигурация сервисов, инициализация SQS и шаблон портфеля находятся в [devops/apps](devops/apps/). Для запуска исходники соседних репозиториев и компиляторы не нужны. [Дополнительные проверки](docs/integration.md).

### Уведомления Data Prep

Data Prep вызывает `zimmes.snapshots.v1.SnapshotService/NotifyPrepared`
по gRPC на `control-plane:9090`. Этот порт доступен только в сети Compose.
Соединение без TLS предназначено для локального стенда. Сначала обновите
образ Control Plane, затем Data Prep. Поле `url` оставлено для старых
клиентов. Для возврата к HTTP удалите `grpc_address` из конфигурации
Data Prep и пересоздайте контейнер. Формат сообщений NATS не изменился.
