# Интеграционный стенд и эталонные замеры

Стенд запускает Data Prep, Control Plane и нативный воркер Cashflow/PV. См. [проверку v2.1](verification-v2.1.md). Ниже также сохранены архивные замеры этапа 0. [План](../../design_draft.md)

## Единый Docker Compose

Начните с [инструкции запуска](../README.md). Для обычного прогона достаточно каталога инфраструктуры и доступа к образам. Команды этого раздела выполняются из каталога с Makefile.

```bash
make compose-up
make check
python3 scripts/check_worker_flow.py --profile heavy --reference --timeout 300
```

Скрипт загружает CSV генератором, после чего уведомление MinIO проходит через HTTP event bridge и LocalStack SQS в Data Prep. Data Prep записывает Parquet и отправляет Control Plane адрес и ревизию объекта. Генератор по умолчанию использует `2026-11-28`. Дата проходит через gRPC, регистрацию, выбор кривых и задачу. Для проверки другого дня задайте `BASELINE_REPORT_DATE=2026-11-30` без флага `--reference`. Control Plane разбивает row groups на батчи, закрепляет файл кривых и публикует задачи `calc.cashflow.v3.tasks` в JetStream `CONTROL_PLANE`. Обычный профиль даёт восемь row groups и три батча при `PREP_ROW_GROUP_ROWS=32` и `BASELINE_BATCH_SIZE=100`.

Стенд использует проект `zimmes-baseline`. HTTP-порты Data Prep **18080** и Control Plane **18081** слушают loopback. Compose и скрипт поддерживают `BASELINE_PREP_PORT` и `BASELINE_CP_PORT`. Бакеты MinIO `raw`, `curated`, `quarantine` и `artifacts` разделяют входные сделки, подготовленные и отклонённые строки и артефакты выполнения.

Успешная проверка требует `results_ready=true`, одного принятого коммита на батч, всех принятых Data Prep сделок в `worker_results.accepted_cashflow` и семи сценариев на поток в `worker_results.accepted_pv`. Скрипт выполняет запросы к представлениям как `zimmes_reader` и проверяет ограничения трёх прикладных ролей. Флаг `--reference` сравнивает хеши денежных потоков и PV с эталоном соответствующей версии движка на исходном профиле и дате. В `baseline-out/<snapshot_id>/` остаются JSON-ответы HTTP, задачи PostgreSQL, сводка принятых строк и логи контейнеров.

Для `--profile coverage --deals 256` проверяются ID из подготовленного Parquet, включая пропуски после карантина. Внешний Parquet должен содержать уникальные ID. Скрипт запускайте на локальном стенде, так как он управляет контейнерами и в сценариях отказа изменяет данные тестового запуска.

Время готовности отсчитывается от запуска генератора до первого наблюдения готового результата. `observation_window_seconds` ограничивает погрешность наблюдения интервалом от предыдущего опроса или старта, если опрос первый. Шаг опроса 0,5 с плюс запрос. `ack_recovery_seconds` учитывает дополнительное ожидание подтверждения после готовности. В бюджет `--timeout` входят генерация, ожидание готовности и восстановление. Подъём сервисов проверяется отдельно, SQL и сверка хешей могут продолжаться после готовности. Для локальной проверки ordinary и heavy используйте 180 с и 300 с соответственно, с точным совпадением хешей и числа строк. Это бюджеты теста, производственный SLO не задан.

### Миграции и переключение контракта

Сервис `migrate` стартует после готовности PostgreSQL и применяет миграции Control Plane перед миграциями воркера. Каждая миграция и её запись в `public.zimmes_schema_migrations` фиксируются одной транзакцией. Для тома, созданного прежним Compose, ограничение `cp_runs_running_curves_check` служит признаком применения миграций 0001–0003. При обнаружении ограничения сервис регистрирует эти миграции в журнале без переисполнения. Повторный запуск мигратора проверяется командой `docker compose -f devops/apps/compose.yaml run --rm --no-deps migrate`.

При смене движка приостановите выдачу, дождитесь терминального состояния старых задач и сверьте принятые результаты. Для зависших запусков сначала определите порядок повтора или отмены. Примените миграции CP по 0005 включительно и Cashflow по 0002, затем обновите CP, Data Prep и воркер согласованно до возобновления выдачи. Не смешивайте обработчики с разными формулами на одном subject. Прогоните ordinary с эталоном. Для отката движка остановите выдачу, завершите активные попытки и верните совместимые версии сервисов вместе. Сохраните журнал, указатели принятых попыток и столбец progress (`processed_deals`).

Control Plane использует `zimmes_control_plane`, воркер — `zimmes_worker`. Имя каждой роли совпадает с её паролем только в локальном Compose.

### Сценарии отказа

Выполняйте проверки на локальном стенде последовательно. `--case preregister` регистрирует запуск до поставки файла и проверяет, что ожидание входа оставляет бюджет попыток. `--case slow-db` занимает блокировку таблицы Cashflow, проверяет заполнение лимита активных задач в JetStream и видимость результатов, затем снимает блокировку и ждёт завершения. Для этого сценария число батчей должно превышать лимит активных задач. До первого события progress действует `BASELINE_QUEUE_TTL` (30 минут). После старта или увеличения числа обработанных сделок PostgreSQL отводит попытке два интервала `BASELINE_LEASE_TTL` (по умолчанию по 5 минут). AckWait брокера задаётся независимо.

```bash
python3 scripts/check_worker_flow.py --case preregister
python3 scripts/check_worker_flow.py --case slow-db --deals 512
python3 scripts/check_worker_flow.py --case stale-source
```

`--case stale-source` приостанавливает воркер, перезаписывает готовый объект с тем же размером после планирования и проверяет отказ из-за несовпадения ETag. Для проверки повтора после коммита временно включите задержку перед отправкой события и уменьшите время ожидания ACK. Скрипт остановит процесс после появления маркера коммита и запустит его снова. Он сверит прежний маркер с принятым результатом после повторной доставки.

```bash
WORKER_ACK_WAIT_MS=10000 WORKER_TEST_PAUSE_BEFORE_PUBLISH_MS=8000 \
  docker compose -f devops/apps/compose.yaml up -d cashflow
python3 scripts/check_worker_flow.py --case replay --deals 32 --min-batches 1
docker compose -f devops/apps/compose.yaml up -d cashflow
```

Следующие проверки выполняются на отдельном стенде. Флаги пропускают первое подтверждение каждого сообщения соответствующего типа. Скрипт ждёт совпадения идентификатора пропуска и повторной доставки, затем сверяет маркеры и доступные читателю строки.

```bash
export BASELINE_LEASE_TTL=8s WORKER_ACK_WAIT_MS=4000
stack=devops/apps/compose.yaml
docker compose -f "$stack" up -d control-plane cashflow
STALL_SECONDS=13 python3 scripts/check_worker_flow.py --case slow-db --deals 512
WORKER_TEST_DROP_ACK=true docker compose -f "$stack" up -d cashflow
python3 scripts/check_worker_flow.py --case task-ack --deals 32 --min-batches 1
CP_TEST_DROP_ACK=true docker compose -f "$stack" up -d control-plane cashflow
python3 scripts/check_worker_flow.py --case result-ack --deals 32 --min-batches 1
unset BASELINE_LEASE_TTL WORKER_ACK_WAIT_MS
docker compose -f "$stack" up -d control-plane cashflow
```

Для позднего коммита скрипт принудительно сокращает срок одной уже записанной попытки и проверяет видимость после повтора.

```bash
stack=devops/apps/compose.yaml
BASELINE_MAX_ATTEMPTS=2 WORKER_TEST_PAUSE_BEFORE_PUBLISH_MS=5500 \
  docker compose -f "$stack" up -d control-plane cashflow
python3 scripts/check_worker_flow.py --case late --reference
docker compose -f "$stack" up -d control-plane cashflow
```

Для сравнения режимов задайте перед `docker compose up -d cashflow` переменные `WORKER_BASELINE_IO=true`, `WORKER_FULL_READ=false`, `WORKER_PV_MODE=scalar`, `WORKER_MAX_ACTIVE=1`. Меняйте один параметр за раз, перезапускайте процесс с пустым кешем и сверяйте хеши. Два слота допускают перекрытие задач. Суммы времени параллельных операций могут превышать время по часам.

### Архивные результаты проверок на Compose

| Проверка | Результат |
|---|---|
| Пререгистрация, обычный портфель | 256 сделок, 3 батча, 17 879 строк Cashflow, 125 153 строк PV. Оба хеша совпали с этапом 0 |
| Тяжёлый портфель | 1 024 сделки, 11 батчей, 727 802 строк Cashflow, 5 094 614 строк PV. Прогон дошёл до `results_ready=true` за 77,6 с. Оба хеша совпали с этапом 0 |
| Блокировка записи PostgreSQL | При двух активных задачах ещё четыре оставались в JetStream. Повторных доставок за время блокировки не было. RSS в обоих замерах составил 64,0 МиБ. После освобождения блокировки приняты все 512 сделок, 35 507 строк Cashflow и 248 549 строк PV |
| Изменение ETag после планирования | Запрос к закреплённой ревизии завершился ответом S3 412. Принятых строк и маркеров коммита нет |
| Остановка после коммита до публикации | JetStream повторно доставил ту же задачу. Control Plane принял прежний коммит с 2 567 строками Cashflow и 17 969 строками PV |

На обычном портфеле три батча используют Parquet размером 136 890 байт с восемью row groups. Три полных чтения потребовали бы 410 670 байт. Замеры включают запросы кривых и начинаются с пустого кеша процесса.

| Вариант чтения | Запросы S3 | Полученные байты |
|---|---:|---:|
| Первый нативный вариант с проекцией | 380 | 160 135 |
| Объединение смежных диапазонов, кеш footer выключен | 39 | 160 135 |
| Объединение диапазонов и локальный кеш footer | 37 | 118 072 |

Для воспроизведения запустите воркер с `WORKER_BASELINE_IO=true` и посмотрите итоговую строку `S3 totals` в логах. Значение `WORKER_FOOTER_CACHE_BYTES=0` выключает повторное использование footer после чтения.

## Локальный прогон ядер для разработчиков

Эта отдельная проверка выполняется из корня полного рабочего дерева с исходниками. Для запуска стенда и make check она не нужна.

Требуются Linux, Go 1.26+, CMake, компилятор с C++20, Python 3, GNU time, lscpu и taskset. Скрипт собирает автономные [программы сравнения](../../benchmarks/) и тестовый декодер из data-prep/internal/baseline. Вход передаётся по пути к файлу. Время подготовки измеряется при хранилище в памяти. Для PV используются 133 точки, деление df на 100 и срок от отчётной даты. Только сквозной стенд проверяет рабочие адаптеры Arrow, NATS, S3 и БД.

```bash
python3 benchmarks/measure_baseline.py --profile ordinary \
  --cpus 4,5,6,7 --repeats 3 --output baseline-out/ordinary.json
python3 benchmarks/measure_baseline.py --profile heavy \
  --cpus 4,5,6,7 --repeats 3 --output baseline-out/heavy.json
python3 benchmarks/measure_baseline.py --profile coverage \
  --cpus 4,5,6,7 --repeats 1 --output baseline-out/coverage.json
```

Номера CPU подбираются по разрешённому набору `taskset -pc $$` и топологии `lscpu -e`. Обычный профиль содержит 256 сделок со сроком от месяца до пяти лет, в тяжёлом — 1024 сделки с 60% веса на сроки от 30 до 40 лет. В обоих используются ANN, RGM и SIMPLE с фиксированным зерном `20261209`. Для эталонов ограничены day-count conventions до ACT/ACT, ACT/ACT ISDA и ACT/365, у RGM задано регулярное правило, максимальный возраст сделки уменьшен до пяти лет для покрытия ставок субсидии. Профиль `coverage` использует полный набор генератора. Отдельно учитываются карантин Data Prep и ошибки расчёта принятых сделок.

Strong scaling рассчитывает одно и то же множество сделок на 1–4 потоках, weak scaling — последовательные префиксы того же портфеля с постоянным числом сделок на поток при стандартном размере портфеля. Скрипт проверяет одинаковые хеши результатов Cashflow на одинаковом входе при каждом числе потоков. Эталонный прогон требует PV для каждой сделки и семи сценариев на каждый cashflow. Файлы временного обмена очищаются. JSON-отчёт содержит логи генерации и подготовки, размеры RAW и Parquet, число row groups, количество потоков выплат, распределение длин графиков, замеры времени, пиковый RSS и финансовые хеши.

## Замеры от 10 декабря 2026 года

Intel Core Ultra 5 125U, 29,9 ГиБ RAM, один узел NUMA. Вычислительные процессы привязаны к CPU 4–7, которые разделяют 2 МиБ L2. Общий L3 — 12 МиБ, AVX2 и FMA доступны. Параллельных прогонов — 1. Go 1.26.5, GCC 13.4.0, CMake 4.2.3. Режим сборки C++ Release. Таблица отражает локальный маршрут до вывода PV.

| Профиль | Сделки Data Prep / Cashflow / PV | Строк Cashflow | Длина графика, медиана / p95 | Строк PV | Время PV | Пик RSS PV |
|---|---:|---:|---:|---:|---:|---:|
| Обычный | 256 / 256 / 256 | 17 879 | 59 / 170 | 125 153 | 0,32 с | 26 МиБ |
| Тяжёлый | 1 024 / 1 024 / 1 024 | 727 802 | 678 / 1 548 | 5 094 614 | 7,03 с | 805 МиБ |
| Полное покрытие генератора | 1 024 / 852 / 852 | 603 868 | 677 / 1 495 | 4 227 076 | 5,73 с | 676 МиБ |

В полном профиле Data Prep принял все строки. Cashflow отклонил 167 сделок из-за неподдерживаемой конвенции расчёта дней и ещё 5 из-за отсутствия регулярного правила. PV посчитан для успешной части в отдельном локальном прогоне. В исторической Go-обёртке любая ошибка сделки завершает весь батч ошибкой.

| Потоки | Strong, из 1 024 сделок, с | Strong, сделок/с | Weak, сделок | Weak, с |
|---:|---:|---:|---:|---:|
| 1 | 1,119 | 916 | 256 | 0,416 |
| 2 | 0,716 | 1 429 | 512 | 0,416 |
| 3 | 0,567 | 1 807 | 768 | 0,416 |
| 4 | 0,466 | 2 196 | 1 024 | 0,416 |

В тяжёлом профиле медианы трёх повторов дают ускорение Cashflow 2,40× на четырёх потоках при фиксированном портфеле. Масштабирование зависит также от числа строк графика. В weak scaling на поток приходилось от 165 тыс. до 182 тыс. строк Cashflow. На обычном профиле измеренные времена слишком малы для вывода о масштабировании. Пакеты Data Prep для этих размеров дают один row group. [Обычный прогон](baseline/ordinary.json), [тяжёлый прогон](baseline/heavy.json), [полное покрытие](baseline/coverage.json)

Проверки Cashflow и PV через CTest прошли с локальной копией GoogleTest 1.15.2. Прошли тесты парсера и подготовки Parquet, а также пакетов Control Plane `service`, `http/runs` и `repository/postgres`. Полная проверка Data Prep упирается в запрет создавать loopback-сокет в тестах S3.

## Корреляция и единицы

| Стадия | Начало и конец наблюдения |
|---|---|
| `prep` | Получение RAW-уведомления → завершение записи curated Parquet и отдельно callback |
| `plan` | Регистрация подготовленного снапшота → сохранение батчей и созданных заданий |
| `queue` | Подтверждение публикации JetStream → получение задачи воркером |
| `read` и `decode` | Открытие объекта → последний прочитанный байт. Затем Parquet → готовые данные для ядра |
| `cashflow` и `pv` | Готовый вход ядра → готовый расчёт стадии |
| `write` и `accept` | Начало записи попытки → коммит. Затем получение события → коммит указателя принятого результата |

Длительность и ожидание измеряются в секундах. Сетевой ввод-вывод и память — в байтах, операции, сделки и сообщения — счётчиками. `run_id`, `batch_id`, `task_id`, `attempt`, `stage` используются для корреляции логов. Для исторического маршрута связь восстанавливается по SQL-заданиям и логам с `snapshot_id` и `task_id`. Пропускная способность принятых сделок станет измеримой после появления записи и принятия попыток.

## Roofline и параметры следующего сравнения

Калибровка использует OpenMP с привязкой потоков и first touch. Три массива суммарно занимают 192 МиБ, что больше LLC тестовой машины. Пропускная способность Triad учитывает полезные байты, два чтения и одну запись. FP64-тест считает две операции на умножение со сложением. Калибратор собирается с `-march=native` отдельно от ядер.

```bash
g++ -std=c++20 -O3 -march=native -ffp-contract=fast -fopenmp \
  benchmarks/roofline_calibration.cpp -o /tmp/zimmes-roofline
OMP_NUM_THREADS=1 OMP_PLACES=cores OMP_PROC_BIND=close OMP_DYNAMIC=false \
  taskset -c 4 /tmp/zimmes-roofline
OMP_NUM_THREADS=4 OMP_PLACES=cores OMP_PROC_BIND=close OMP_DYNAMIC=false \
  taskset -c 4-7 /tmp/zimmes-roofline
```

Медианы пяти отдельных запусков калибратора:

| Потоки | Triad, ГБ/с полезного трафика | FP64, GFLOP/s |
|---:|---:|---:|
| 1 | 20,42 | 24,17 |
| 4 | 21,11 | 90,24 |

Дизассемблирование калибратора содержит векторные FMA-инструкции. Цифры зависят от выбранных CPU и измеряют синтетические тесты. [Сырые замеры](baseline/roofline.txt)

Cashflow и PV сейчас измеряются вместе с историческим текстовым вводом и выводом. Для точки на Roofline нужны FLOP/s ядер и трафик между ядром и DRAM, дополнительно L2 и LLC, отдельно от S3, Parquet и текстового обмена. Арифметическая интенсивность равна FLOP на байт трафика соответствующего уровня памяти. В окружении `perf_event_paranoid=4`, проверка счётчиков `cycles,instructions` отклонена. Для численной точки приложения потребуется доступ к аппаратным счётчикам. [Методика NERSC](https://docs.nersc.gov/tools/performance/roofline/)

| Область | Что сравнивать на тех же портфелях |
|---|---|
| Cache-aware scheduling и memory bandwidth | Однородные группы по длинам графиков и рабочий объём батча относительно L2/LLC. Сопоставлять время, байты DRAM и промахи кеша |
| SIMD/AVX | Скалярный и векторный пути с runtime-выбором по CPU. Сверять финансовые результаты и время полного батча |
| CPU affinity и NUMA | Привязка потоков, локальное размещение буферов и first touch. Межузловой трафик измерять на машине с несколькими NUMA-узлами |
| OpenMP или Intel oneTBB, work stealing | Сравнить статическое разбиение и динамическое распределение на тяжёлом портфеле по tail latency и масштабированию |
| Adaptive batch sizing | Сравнить фиксированный батч с адаптацией к числу потоков выплат на сделку и бюджету удерживаемых байтов |
| YaFF | Для локальных неизменяемых справочников без Arrow, в первую очередь исторических ставок или локального снимка коэффициентов. Оценивать прямое чтение через mmap, цену построения, память и равенство исходных значений |

YaFF планируется для данных, которые C++-воркер читает локально. На этапе 0 `rates.json` служит историческим входом Cashflow, CSV — входом Data Prep, Parquet — форматом снапшота. Для будущего YaFF-кеша контрольными данными служат те же ставки. [Документация YaFF](https://yaff.tech/docs/en/)

## Нагрузочный тест S3 и small_ui

Цель в 100 секунд для 1 500 000 сделок пока не подтверждена. Команды выполняются
из `infrastructure` с соседними репозиториями проекта. Нужны Docker Compose v2,
доступ к GHCR, свободные порты 18080, 18081 и 28082, а также минимум 30 ГиБ
на хосте. Отдельно проверьте свободное место внутри Docker VM.

```bash
export COMPOSE_PROJECT_NAME=irrbb-bench COMPOSE_PROFILES=reports
export COMPOSE_FILE=devops/apps/compose.yaml:devops/apps/native.yaml
export ZIMMES_COMPOSE_FILE="$COMPOSE_FILE"
export NATIVE_WORKER_IMAGE=irrbb-worker:bench PULL_POLICY=missing
export CONTROL_PLANE_TAG=bench DATA_PREP_TAG=bench
export BASELINE_MAX_ATTEMPTS=3 WORKER_BATCH_ROWS=1024
(cd ../small_ui && npm ci && npm run build)
docker build -t ghcr.io/tzimmesteam/control-plane:bench ../control-plane
docker build --build-arg MAIN_PACKAGE=./cmd/prep -t ghcr.io/tzimmesteam/data-prep:bench ../data-prep
docker build -f ../tzummes_team_calculation_worker/Dockerfile -t "$NATIVE_WORKER_IMAGE" ..
docker compose --profile tools pull generator
docker compose up -d --wait
python3 scripts/benchmark_report.py --deals 4096
python3 scripts/benchmark_report.py
```

Сначала проверьте малый прогон. Повторите последнюю команду минимум три раза,
сохраняя и превышения лимита. Для остановки используйте `docker compose stop`.
Тома сохраняются. Чтобы вернуться к обычному стенду, остановите тестовый и
в новом терминале запустите `make compose-up` из `infrastructure`.

Профиль `million` содержит короткие сделки SIMPLE с фиксированной ставкой
и выплатами в конце срока. Нативный режим группирует до 2 048 сделок в батч
при 1 024 строках в группе Parquet. Для коротких сделок выше выбран блок воркера в 1 024 строки. Проверяются база и шесть шоков.
Результаты этого профиля нельзя переносить на смешанный портфель.

Control Plane пишет время первой попытки отправки и принятия после фиксации
транзакции. Python в контейнере curves читает summary через nginx small_ui
с паузой 100 мс между запросами. Обе стороны используют CLOCK_MONOTONIC
одного ядра Linux. Время заканчивается после получения тела ответа.
Отрисовка React, генерация исходного CSV и подготовка до отправки исключены.

В `timings/timing-*/` сохраняются параметры генератора, образы, события,
ответ UI и итоговый `timing.json`. Поле `target_passed` учитывает размер
портфеля. `retries` считает новые задачи для тех же батчей, `republishes`
считает повторные публикации той же задачи. Длительность самого медленного
батча включает повторы. `stats.jsonl` содержит выборки Docker по CPU, памяти
и накопленному сетевому трафику с начала жизни контейнеров. Сбор начинается
перед генерацией, поэтому эти счётчики нельзя считать точным трафиком расчёта.

### Проверка с пятью экземплярами Control Plane

Для второго профиля используйте Compose с поддержкой `!reset`. Сначала
соберите образы и задайте переменные из предыдущего раздела. Затем выполните
следующие команды в той же оболочке после окончания одиночного замера.

```bash
export COMPOSE_PROJECT_NAME=irrbb-parallel REPORT_UI_PORT=28182 BASELINE_PREP_PORT=18180
export COMPOSE_FILE=devops/apps/compose.yaml:devops/apps/native.yaml:devops/apps/benchmark.yaml
export ZIMMES_COMPOSE_FILE="$COMPOSE_FILE"
docker compose up -d --wait --pull never
python3 scripts/benchmark_report.py --deals 16384
python3 scripts/benchmark_report.py
```

Внешний порт Control Plane отключён, чтение идёт через nginx. Пять экземпляров
обрабатывают события общего потребителя JetStream. Для этого профиля выбран
батч до 8 192 сделок, группы Parquet по 4 096 строк и блок воркера в 2 048
строк. Один C++-воркер обрабатывает до четырёх заданий одновременно с лимитом
памяти 1 ГиБ. Меняется сразу несколько параметров, поэтому разница во времени
характеризует конфигурацию целиком.

[Замеры на 1,5 млн сделок от 15 декабря 2026 года](benchmarks/irrbb-2026-12-15/README.md)

## Матрица НТ и асинхронный импорт

[Протокол измерений x86_64](benchmarks/nt-x86-2026-12-15/README.md).
Используйте отдельный Compose-проект с подготовленными образами, как в разделе
нагрузочного теста выше. Нужен собранный dist из small_ui. В том же терминале
задайте следующие переменные. Пароль должен совпадать у всех экземпляров
Control Plane и ClickHouse, в браузер он не передаётся.

```bash
export COMPOSE_PROJECT_NAME=irrbb-nt COMPOSE_PROFILES=reports,analytics
export COMPOSE_FILE=devops/apps/compose.yaml:devops/apps/native.yaml:devops/apps/benchmark.yaml
export ZIMMES_COMPOSE_FILE="$COMPOSE_FILE"
export REPORT_CH_URL=http://clickhouse:8123
export REPORT_CH_PASSWORD="$(openssl rand -hex 24)"
export NT_WORKERS=4 NT_THREADS=2 NT_PLANES=5 NT_GROUP=4096 NT_BATCH=8192 NT_ROWS=2048 NT_ACTIVE=1
docker compose up -d --wait --pull never
python3 scripts/load_matrix.py repeat --workers 4 --group 4096 --output timings/final
for run in timings/final/repeat-*/timing-*; do python3 scripts/check_analytics.py "$run" || break; done
python3 scripts/accept_reports.py --reference docs/benchmarks/irrbb-2026-12-15/parallel timings/final/repeat-*/timing-*
python3 scripts/export_report.py timings/final/repeat-1/timing-*
```

Команда repeat выполняет три последовательных запуска. Время заканчивается
после ответа summary через nginx. Статус target_passed относится к скорости
и проверке OOM, итоговую приёмку определяет accept_reports.py после сверки
ClickHouse. Для измерения без аналитики задайте пустой REPORT_CH_URL и
отдельный проект. При включении импорта будут обработаны также старые отчёты
в той же базе. Доступ ClickHouse к бакету и ключам S3 не нужен. Импортёр
читает зафиксированные версии Parquet, записывает строки в отдельное поколение
и сверяет SHA-256, порядок строк и финансовые итоги перед активацией в PostgreSQL.
Старые и незавершённые поколения физически остаются в таблице. Для запросов
используйте только generation текущей активной ревизии из cp_report_imports.
После трёх ошибок повтор планируется через 10 минут. Если поколение потеряно,
запрос деталей или экспорта переключается на S3 и ставит отчёт в очередь.
При полном удалении таблицы сначала восстановите DDL из migrations/clickhouse.
При обрыве уже начатого ответа клиенту нужно повторить запрос.

Для исследования масштабирования и настройки параметров выполните следующие
команды на работающем изолированном стенде. Параметр --deals по умолчанию
равен 1500000. Сохраняйте место для каждого нового снимка и версий объектов.
Для коротких SIMPLE доступен --compact-storage с резервом 10 ГиБ и бюджетом
2 КиБ на сделку по измеренным объёмам. Проверка касается файловой системы
текущего каталога. Контролируйте отдельно Docker, S3 и временные файлы XLSX.
Прогноз для длинных и смешанных портфелей консервативный, зависит от графика.

```bash
python3 scripts/load_matrix.py scale --group 4096 --deals 65536 --output timings/scale
python3 scripts/load_matrix.py tune --workers 4 --deals 16384 --output timings/tune
for profile in ordinary annuity floating prepayment heavy dense; do
  python3 scripts/benchmark_report.py --profile "$profile" --deals 256 --output "timings/$profile"
done
```

В scale каждый воркер выполняет одно задание. В tune размер группы по умолчанию
2048, чтобы все размеры батча вмещали хотя бы одну группу. Число одновременных
заданий ограничено числом потоков. После изменения числа реплик nginx
перезапускается для обновления адресов. Результаты несовместимых профилей
сравнивайте по числу строк и времени, а не только по количеству договоров.

### Сбои на одноразовом стенде

check_analytics.py с --faults останавливает ClickHouse, сверяет чтение из S3,
запускает сервер и меняет ссылку тестового отчёта на отсутствующее поколение.
Затем проверяет переимпорт. Используйте отдельную тестовую базу.

```bash
export COMPOSE_PROJECT_NAME=irrbb-fault-test COMPOSE_PROFILES=reports REPORT_CH_URL=''
export REPORT_UI_PORT=28382 BASELINE_PREP_PORT=18380
export NT_BATCH=2048 NT_GROUP=1024 WORKER_ACK_WAIT_MS=5000 WORKER_TEST_DROP_ACK=true
export BASELINE_MAX_ATTEMPTS=3 BASELINE_LEASE_TTL=20s
docker compose up -d --wait --pull never
for fault in worker redelivery nats minio control-plane reporter; do
  python3 scripts/fault_report.py "$fault" --reference timings/scale/NT-03/timing-* --output timings/faults
done
export COMPOSE_FILE="$COMPOSE_FILE:devops/apps/interrupt-upload.yaml" WORKER_TEST_DROP_ACK=false
export ZIMMES_COMPOSE_FILE="$COMPOSE_FILE"
docker compose up -d --wait --no-deps --pull never --force-recreate upload-probe cashflow
python3 scripts/benchmark_report.py --deals 65536 --output timings/faults/upload
docker compose logs upload-probe
docker compose stop
```

Прокси обрывает первый PUT файла CF на середине тела. Сопоставьте строки
и итоги с NT-03. Reporter работает внутри Control Plane. Тест инициирует
перезапуск при состоянии reporting, точный момент остановки зависит от Docker.
