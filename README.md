# Zimmes · интеграционный стенд

[Нагрузочный тест S3 и small_ui на 1,5 млн сделок](docs/integration.md#нагрузочный-тест-s3-и-small_ui)

## Запуск

Из корня инфраструктуры выполните одну команду.

```bash
make up
```

Откройте [small_ui](http://127.0.0.1:28082/) и введите идентификатор расчёта. Команда запускает проект `zimmes` с S3, ClickHouse, интерфейсом отчётов, Data Prep, NATS, PostgreSQL и LocalStack. Пять экземпляров Control Plane работают за nginx. Четыре расчётных воркера используют по два потока и одно активное задание. Батч содержит до 8192 сделок, группа Parquet — 4096 строк, блок воркера — 2048 строк. Профиль МАИ включён для `PORT_RISKS`.

Требуются Linux, Docker с Compose v2.40+ и BuildKit, Git с поддержкой SHA-256, Make, curl и Python 3.10+. При первом запуске [скрипт сборки](scripts/stack_images.py) получает исходники недостающих образов по закреплённым коммитам GitHub и собирает их во временном каталоге. Нужен доступ к репозиториям и реестрам зависимостей. Далее используются локальные образы. Для обновления версии поменяйте одновременно полный SHA в скрипте и тег в Compose. Воркер собирается вместе с закреплённой PV-библиотекой.

При первом запуске создаётся пароль ClickHouse в локальном `.env` с правами 0600. Для существующего стенда сохраните прежний пароль. Настройки из [.env.example](.env.example) необязательны. При смене проекта со старого `zimmes-baseline` предварительно остановите его, чтобы освободить порт Data Prep. Старые тома автоматически не переносятся.

| Команда | Что делает |
|---|---|
| `make ps` | Показывает сервисы, включая штатно завершившиеся migrate и bucket-init |
| `make health` | Проверяет UI, Data Prep и доступ к таблице ClickHouse |
| `make check` | Отправляет 256 синтетических сделок, проверяет отчёт S3 и сверяет покрытие, сценарии и суммы ClickHouse |
| `make logs` | Показывает логи |
| `make down` | Останавливает проект с сохранением томов |
| `make package` | Создаёт архив для запуска без локальных паролей и результатов |

## Миграции и конфигурация

[Мигратор](devops/apps/migrate.sh) сначала применяет [Control Plane](migrations/control-plane/), затем [результаты воркера](migrations/worker/). Имена уже применённых версий сохраняются в `public.zimmes_schema_migrations`. Добавляйте новые SQL-файлы со следующим номером в соответствующий каталог. Перед изменением схемы существующего стенда сохраните резервную копию БД.

Конфигурация сервисов, инициализация SQS и шаблон портфеля находятся в [devops/apps](devops/apps/). Компиляция выполняется в Docker. [Дополнительные проверки](docs/integration.md).

### Уведомления Data Prep

Data Prep вызывает `zimmes.snapshots.v1.SnapshotService/NotifyPrepared`
по gRPC на `control-plane:9090`. Этот порт доступен только в сети Compose.
Соединение без TLS предназначено для локального стенда.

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
внутренним форматом кеша ставок C++.

Перед обновлением завершите активные задачи и обновите все три сервиса
вместе. Новые воркеры читают только Protobuf v3. Сообщения на других
subjects не обрабатываются.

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
