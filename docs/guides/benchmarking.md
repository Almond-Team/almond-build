# Бенчмарки на Windows

## Введение

Тестовый пример `examples/qualification/benchmarking` измеряет сумму квадратов для массивов из 64, 512 и 4096 элементов. Xmake и Bazel используют один Conan-граф с Google Benchmark 1.10.0. Правило `almond.benchmark` подключает разрешённый компонент к цели Xmake.

## Измерение и сравнение

Создайте Conan-профили режима `profile`. Для HTML один раз подготовьте закреплённые версии Plotly и его зависимостей в кеше проекта.

Профиль `measurement` задаёт прогрев 0,5 с, минимальное время одного повторения 0,2 с и 20 повторений на размер. В отдельной серии бенчмарк сохраняет исходный JSON Google Benchmark, SHA‑256 EXE, компилятор, toolset, SDK, CRT, CPU, идентификатор машины, ОС, ISA, backend и параметры измерения. Прогон GitHub Actions выполняет smoke Xmake и Bazel и сохраняет артефакты каждого сборщика. Именованные базы создаются из локальных серий и серий режима `measurement`.

### Пример серии измерений

```powershell
$toolchain = python -B scripts/doctor.py --toolchain-only --compiler msvc --cppstd 20 `
    --mode profile --write-profiles --profile-dir build/q/bench-profiles | ConvertFrom-Json
$profile = $toolchain.profiles.directory
python -B scripts/benchmarks.py prepare-report
python -B tests/qualification/verify_benchmarks.py --work build/q/bench-first --profile-dir $profile `
    --kind measurement --testbed workstation --history build/benchmark-history --html
```

### Пример сравнения с базой

Без `--baseline` скрипт выбирает последний сопоставимый прогон из `--history`. Для сравнения с именованной базой сохраните серию и используйте то же имя в следующем запуске. Базы и история сохраняются на диске этой рабочей станции.

```powershell
python -B scripts/benchmarks.py baseline reference-xmake `
    --series build/q/bench-first/report/xmake/series.json --history build/benchmark-history
python -B scripts/benchmarks.py report --series build/q/bench-first/report/xmake/series.json `
    --baseline build/benchmark-history/baselines/reference-xmake.json --output build/benchmark-report.html
```

Именованную базу Xmake передавайте при запуске одного EXE через `scripts/benchmarks.py run --builder xmake --baseline reference-xmake`. При сборке обоих примеров удобно сравнивать каждый со своим предыдущим прогоном. Проверка сопоставимости учитывает сборщик, машину, тип серии, инструментарий, размеры задач, количество потоков и параметры измерения. SHA‑256 позволяет отличать версии EXE в сравниваемых прогонах.

### Как читать отчёт

Консоль и автономный HTML показывают среднее wall time, стандартное отклонение, дисперсию, медиану, p95 и 95% бутстрэп-интервалы. Для сопоставимой базы выводится изменение среднего в процентах. Регрессия отмечается, когда весь интервал лежит выше +1%. Если интервал пересекает границу шума, результат считается неопределённым.

## История Bencher

Размещение постоянной истории Almond пока открыто. Bencher Cloud обслуживает поставщик. При Self-Hosted команда Almond запускает Console и API в контейнерах на своей рабочей станции или сервере и отвечает за хранение данных, обновления и доступ. Оба варианта принимают исходный JSON Google Benchmark через CLI. [Bencher Cloud](https://bencher.dev/docs/tutorial/quick-start/) · [Bencher Self-Hosted](https://bencher.dev/docs/tutorial/self-hosted/)

`python -B scripts/bencher_history.py prepare` подготавливает закреплённый Windows CLI в кеше. `probe --host <API> --output <новый каталог>` собирает локальный предпросмотр запроса из вымышленных измерений. В проверенной версии 0.6.17 `--dry-run` завершает команду до отправки и может добавлять производные сведения о машине в локальный лог. Официальный адаптер проверен отдельно на исходниках того же тега. Он преобразовал контрольные 100 и 150 нс в ожидаемые значения одной метрики. [Реализация CLI 0.6.17](https://github.com/bencherdev/bencher/blob/v0.6.17/services/cli/src/bencher/sub/run/mod.rs)

После выбора сервера команда `publish` принимает явные `--host`, `--project`, `--branch`, `--testbed` и `--raw`. Токен передаётся по штатному механизму Bencher. Для постоянной истории нужны стабильные testbed и единицы измерения.

## Дополнительные измерения

`tests/qualification/verify_optional.py` собирает каждый вариант как отдельную Conan-конфигурацию. Опции `nanobench`, `catch2_benchmark` и `celero` провели отдельные короткие измерения `SumSquares` на Windows.

| Опция | Когда применять |
|---|---|
| nanobench | Малые операции с адаптивными эпохами и выводом в консоли |
| Catch2 Benchmark | Замер рядом с функциональной проверкой Catch2, где важен один сценарий с общими данными |
| Celero | Эксперименты с базовой реализацией и несколькими параметрами задачи |

Три прогона подтверждают запуск инструментов. Для общей истории сохраняется формат Google Benchmark.

### CodSpeed на C++-примере

CodSpeed Runner 5.8.1 прошёл локальную проверку в Debian 12 x64 под QEMU. Пример использует скалярное ядро из тестов SIMD. Процесс вернул `codspeed_checksum=87392256`, а Callgrind-профиль содержит символ ядра и ненулевой счётчик `Ir`. Это квалификация запуска и формата измерений CPU-симуляции.

```bash
c++ -std=c++20 -O2 -g -fno-omit-frame-pointer -I examples/qualification/simd \
    examples/qualification/benchmarking/codspeed_probe.cpp examples/qualification/simd/scalar.cpp \
    -o codspeed-probe
codspeed setup -m simulation
sudo unshare --net --setgid "$(id -g)" --setuid "$(id -u)" -- env \
    HOME="$HOME" XDG_CONFIG_HOME="$HOME/.config" USER="$USER" LOGNAME="$USER" \
    "$(command -v codspeed)" exec -m simulation --skip-upload --skip-setup \
    --profile-folder "$PWD/codspeed-profile" -- ./codspeed-probe
```

Для контрольного измерения использовано отдельное сетевое пространство гостя. Параметры `--skip-upload` и `--skip-setup` доступны в закреплённой версии runner для локальной диагностики. Релиз публикует Linux и macOS сборки. На Windows подтверждён запуск через Linux-гостя. [Релиз CodSpeed Runner](https://github.com/CodSpeedHQ/codspeed/releases/tag/v5.8.1) · [Исходный код параметров runner](https://github.com/CodSpeedHQ/codspeed/blob/v5.8.1/src/cli/shared.rs)

## Границы интерпретации

Локальные результаты контрольного примера проверяют отчёт и схему сравнения. Они измеряют только собственную операцию на текущей машине. Для переноса выводов на продукт нужна репрезентативная нагрузка на целевой конфигурации. CPU-симуляция CodSpeed подтверждает возможность получить профиль инструкций. Публикация истории требует выбранного сервера и доступа к нему. [Параметры CLI для измерений](../reference/cli.md#perf-и-inspect)
