# Zimmes · интеграционный стенд

[Нагрузочный тест S3 и small_ui на 1,5 млн сделок](docs/integration.md#нагрузочный-тест-s3-и-small_ui)

## Nomad на сервере

Выполняйте команды из корня infrastructure на подготовленном узле Linux amd64.

```bash
make up
make ps
make down
```

`make up` проверяет задания и скачивает пять образов из GHCR по SHA коммитов в
[devops/nomad/job.py](devops/nomad/job.py). Это Control Plane, Data Prep, Event Bridge,
Cashflow с PV и Dashboard. Сторонние сервисы используют образы из Compose.
Локальных сборок нет. Для отдельной загрузки проектных образов выполните `make pull`.

Порядок запуска — хранилища и очереди, миграции и бакеты, расчётные сервисы,
Dashboard с внутренним шлюзом и внешний HTTPS. После выполнения обеих задач
`ft-init` статус `dead` с двумя завершёнными задачами ожидаем.
Локальная проверка доступна через `curl -fsS http://127.0.0.1:61945/dashboard/runs`.

На новом выделенном сервере нужны Docker с Compose v2, Bash, Make, Python 3,
OpenSSL, curl и права на Docker. Выполните `make nomad-install` один раз
с доступом к sudo. Установщик настраивает односерверный агент с ACL, сеть
`ft-private` и хранит токен в `~/FinTech/tools/nomad.token`. По умолчанию
нужно около 24 000 МГц и 43 ГиБ доступной памяти. Число реплик задают
`PLANES` и `WORKERS`, дату оценки задаёт `REPORT_DATE`.

Перед первым запуском поместите ключ API кривых в `~/FinTech/tools/curve.key`
с правами 600. Сохраните созданный при первом запуске `ch.key` для повторного
использования с той же базой. Скопируйте `devops/nomad/edge.conf.example` в
`devops/nomad/edge.conf` и замените примеры адресов на локальный адрес узла,
публичный адрес API и разрешённый исходящий IP Metabase. Разместите действующий
сертификат и ключ в `/etc/fintech-edge/{fullchain.pem,privkey.pem}`.
Настройте продление сертификата на узле отдельно.

Перед остановкой дождитесь завершения расчётов и опустошения очереди SQS
в LocalStack. Она временная. `make down` останавливает только задания
`ft-edge`, `ft-web`, `ft-app`, `ft-init`, `ft-store`. Агент Nomad продолжает
работать. Данные PostgreSQL, ClickHouse, JetStream и MinIO остаются
в `/var/lib/fintech-data`.

## Локальный стенд Docker Compose

Для запуска достаточно этой папки с Makefile. Нужны Docker с Compose v2 с поддержкой `--wait`, Make и curl от 7.71. Сборка приложений происходит в CI. Основная платформа стенда — Linux amd64.

### Запуск Compose

```bash
make compose-up
make compose-ps
```

Команда скачивает пять проектных образов, поднимает PostgreSQL, JetStream, LocalStack и MinIO, применяет SQL и ждёт готовности [Control Plane](http://127.0.0.1:18081/readyz) и [Data Prep](http://127.0.0.1:18080/health/ready). Состояние Exited (0) у migrate и bucket-init означает успешное завершение инициализации.

Перед первым запуском образы должны быть опубликованы в GHCR. Для закрытых пакетов выполните `docker login ghcr.io` с учётной записью, которой доступно чтение пакетов. Ошибки denied и unauthorized требуют проверки доступа и наличия нужной версии. Стенд использует локальные пароли и публикует HTTP только на loopback.

| Команда | Что делает |
|---|---|
| `make check` | Скачивает генератор и проверяет 256 сделок по хешам Cashflow и PV. Требуется Python 3.10+ |
| `make logs` | Показывает логи до Ctrl+C |
| `make compose-down` | Останавливает стенд и сохраняет тома |
| `make compose-pull` | Скачивает все образы, включая генератор |
| `make config` | Проверяет Compose без запуска |
| `make package` | Создаёт архив для передачи стенда без кода сервисов, локальных секретов и результатов прогонов |

### Версии образов Compose

По умолчанию используется `ghcr.io/tzimmesteam` и тег `latest`. Каждый стабильный выпуск `vX.Y.Z` обновляет также `latest`. Предварительные выпуски доступны по тегу версии. У приложений независимые версии. Для воспроизводимого запуска задайте теги согласованного набора в окружении. Для зеркала переопределите `ZIMMES_REGISTRY`, включая пространство имён без завершающего слеша.

| Образ | Репозиторий сборки | Переменная |
|---|---|---|
| control-plane | control-plane | CONTROL_PLANE_TAG |
| control-plane-curves | control-plane | CURVES_TAG |
| data-prep | data-prep | DATA_PREP_TAG |
| data-prep-event-bridge | data-prep | EVENT_BRIDGE_TAG |
| tzummes_team_calculation_worker | tzummes_team_calculation_worker, включая библиотеку PV | CASHFLOW_TAG |
| deals-generator | deals-generator | GENERATOR_TAG |

После скачивания можно использовать `make compose-up PULL_POLICY=never` и `make check PULL_POLICY=never` с теми же тегами. Для сторонних компонентов используются стандартные публичные образы. Для изменения портов экспортируйте `BASELINE_CP_PORT` и `BASELINE_PREP_PORT` перед запуском и проверкой.

## Миграции и конфигурация

[Мигратор](devops/apps/migrate.sh) сначала применяет [Control Plane](migrations/control-plane/), затем [результаты воркера](migrations/worker/). Имена уже применённых версий сохраняются в `public.zimmes_schema_migrations`. Добавляйте новые SQL-файлы со следующим номером в соответствующий каталог. Перед изменением схемы существующего стенда сохраните резервную копию БД.

Конфигурация сервисов, инициализация SQS и шаблон портфеля находятся в [devops/apps](devops/apps/). Для запуска исходники соседних репозиториев и компиляторы не нужны. [Дополнительные проверки](docs/integration.md).

### Уведомления Data Prep

Data Prep вызывает `zimmes.snapshots.v1.SnapshotService/NotifyPrepared`
по gRPC на `control-plane:9090`. Этот порт доступен только в сети Compose.
Соединение без TLS предназначено для локального стенда.

### Контракты сервисов

Каталог [contracts](contracts) содержит исходные схемы. Для запуска через
`make compose-up` генераторы и соседние репозитории не нужны.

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
