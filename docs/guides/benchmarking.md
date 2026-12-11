# Бенчмарки на Windows

## Введение

Тестовый пример `examples/benchmarking` измеряет сумму квадратов для массивов из 64, 512 и 4096 элементов. Xmake и Bazel используют один Conan-граф с Google Benchmark 1.10.0. Правило `almond.benchmark` подключает разрешённый компонент к цели Xmake.

## Запуск и проверка

В проекте с объявленными benchmark-целями выберите профиль, backend и цель. Аргументы после `--` получает исполняемый файл.

```powershell
almond perf bench list --profile release
almond perf bench run --backend xmake --profile release --target operation_benchmarks -- --benchmark_min_time=0.01s --benchmark_out_format=json --benchmark_out=results.json
```

Для нативного Bazel укажите label цели, например `//:operation_benchmarks`. Windows smoke собирает и запускает цели обоих сборщиков и проверяет измерения для размеров 64, 512 и 4096. Smoke проверяет работоспособность, а сопоставимые серии требуют согласованных параметров сборки и измерения. [Windows smoke](../../.github/workflows/windows-benchmarks.yml)

Команды `almond perf bench baseline` и `almond perf bench report` сохраняют сравниваемую базу и формируют HTML/JSON из совместимых серий. Для подготовки Bencher используйте `almond perf bench prepare`. `probe` создаёт пробный запрос локально. `publish` отправляет указанный результат на настроенный сервер. [Справочник perf bench](../reference/cli.md#perf)

## Дополнительные измерения

Дополнительные связанные тестовые варианты используют отдельные Conan-конфигурации. Опции `nanobench`, `catch2_benchmark` и `celero` провели отдельные короткие измерения `SumSquares` на Windows.

| Опция | Когда применять |
|---|---|
| nanobench | Малые операции с адаптивными эпохами и выводом в консоли |
| Catch2 Benchmark | Замер рядом с функциональной проверкой Catch2, где важен один сценарий с общими данными |
| Celero | Эксперименты с базовой реализацией и несколькими параметрами задачи |

Три прогона подтверждают запуск инструментов. Для общей истории сохраняется формат Google Benchmark.

### CodSpeed на C++-примере

CodSpeed Runner 5.8.1 прошёл локальную проверку в Debian 12 x64 под QEMU. Пример использует скалярное ядро из тестов SIMD. Процесс вернул `codspeed_checksum=87392256`, а Callgrind-профиль содержит символ ядра и ненулевой счётчик `Ir`. Это квалификация запуска и формата измерений CPU-симуляции.

```bash
c++ -std=c++20 -O2 -g -fno-omit-frame-pointer -I examples/simd \
    examples/benchmarking/codspeed_probe.cpp examples/simd/scalar.cpp \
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
