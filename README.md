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
Data Prep и пересоздайте контейнер.

### Контракты сервисов

Каталог [contracts](contracts) содержит исходные схемы. Для запуска через
`make up` генераторы и соседние репозитории не нужны.

| Канал | Формат и схема | Отправитель → получатель |
|---|---|---|
| `SnapshotService.NotifyPrepared` | [gRPC v1](contracts/zimmes/snapshots/v1/snapshot.proto) | Data Prep → Control Plane |
| `calc.cashflow.v3.tasks` | [Task](contracts/zimmes/cashflow/v3/cashflow.proto) | Control Plane → Cashflow |
| `calc.cashflow.v3.events` | [WorkerEvent](contracts/zimmes/cashflow/v3/cashflow.proto) | Cashflow → Control Plane |

В JetStream передаётся бинарный Protobuf. Тип определяется по subject.
Каждое событие содержит один вариант из `progress`, `success`, `failure`.
При успехе Control Plane проверяет маркер завершения в БД. YaFF остаётся
внутренним форматом кеша ставок C++. Версия плана в БД и версия движка не меняются.

Оба образа должны поддерживать v3. При поэтапном обновлении сначала
запустите `NATS_PROTOBUF=false make up`, обновите оба образа и переключите их
вместе через `make up`. Для одновременного завершения ранее поставленных
задач JSON v2 используйте `COMPOSE_PROFILES=drain-v2 make up`. Проверьте,
что durable `cashflow-v2` не имеет ожидающих сообщений и подтверждений,
затем остановите дополнительный воркер командой
`docker compose -f devops/apps/compose.yaml --profile drain-v2 stop drain-v2`.
Перед возвратом к v2 дождитесь завершения задач v3. Переключение формата
не переносит старые сообщения между очередями.

### Работа со схемами

Расположите infrastructure, control-plane, data-prep и
tzummes_team_calculation_worker рядом. Для воспроизводимой генерации
используйте protoc 29.3, Buf 1.50.0 и следующие Go-плагины в PATH.

```sh
go install google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.12
go install google.golang.org/grpc/cmd/protoc-gen-go-grpc@v1.5.1
make contracts
make contracts-check
```

Команда `make contracts` обновляет локальные копии и Go-код потребителей.
CMake генерирует C++ при сборке воркера. Зафиксируйте обновления вместе
с изменениями Infrastructure. Команда `make contracts-check` проверяет
соответствие без записи в репозитории. CI проверяет формат и линтинг,
а в PR сравнивает схемы с базовой веткой после появления в ней первой версии.
Для новых полей используйте свободные номера. Удалённые имена и номера
помечайте `reserved`. Для несовместимых изменений создайте новую версию
пакета и отдельные subjects.
