# Профилирование Windows

## Введение

Режим `profile` сочетает оптимизацию и полные символы. Проверка сравнивает GUID и Age в EXE и PDB и сохраняет SHA‑256 обоих файлов. Для анализа трассы нужен именно тот EXE и PDB, на которых она записана. Математические продукты Almond в проверке не участвуют.

## WPR и WPA

`verify_profiling.py` записывает CPU sampling, переключения и ожидания для тестового процесса. Вариант `--markers` добавляет к CPU-профилю `qualification-phases.wprp`. Провайдер приложения отправляет `Ready`, `ComputationStart` и `ComputationEnd` с PID и порядком событий в той же ETL. В WPA можно сопоставить `Ready` с началом процесса, а начало и конец фазы дают её время по часам ETW.

### Пример записи и анализа

Сценарии исходного прогона сохранены в истории Git. [verify_profiling.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_profiling.py), [profile_report.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/scripts/profile_report.py)

### Результаты и профили записи

Сбор читает состояние WPR перед стартом, завершает собственную запись в `finally` и проверяет состояние после. Для тестовой трассы WPA экспортировал выборочный и точный учёт CPU для нужного PID. Xperf разрешил горячую функцию в EXE по совпадающему PDB. Отчёт `hotspots.json` даёт self и total по выборкам, длительности блокировок и ожиданий планировщика. Self — выборка на вершине стека. Total учитывает все выборки, в стеке которых присутствует функция.

Встроенные профили проверены через `wpr -profiledetails`. Для остальных задач используйте их по необходимости.

| Задача | Профиль | События или поставщики |
|---|---|---|
| CPU sampling и потоки | `CPU` | SampledProfile, CSwitch, ReadyThread, ProcessThread, Loader |
| Heap | `Heap` | HeapAllocation, HeapReallocation, heap collector |
| Виртуальная память | `VirtualAllocation` | VirtualAllocation, ProcessThread, Loader |
| Диск | `DiskIO` | DiskIO, DiskIOInit |
| Файлы | `FileIO` | FileIO, FileIOInit, DiskIO |
| GPU scheduling | `GPU` | Microsoft-Windows-DxgKrnl, D3D10Level9, контекстные переключения |
| Запуск приложения | `GeneralProfile` | ProcessThread, Loader, DiskIO, CPU и планировщик |

Для контрольного EXE собственный профиль нужен только для событий приложения. Для анализа времени Vulkan compute используйте отметки времени GPU или Tracy Vulkan в соответствующем потребителе. [Профили WPR](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/authoring-recording-profiles)

## Форматы просмотра

Скрипт анализа формирует `stacks.folded`, интерактивный `flamegraph.html`, `cpu.speedscope.json` и `windows.perfetto.json`. Для HTML используется тот же кеш Plotly, что и у бенчмарков. Скорректированные стеки представляют CPU-выборки. В Perfetto отдельно показаны интервалы блокировки и готовности потока, если исходная запись содержит обе границы.

### Примеры открытия

В Perfetto выберите **Open trace file** и откройте `windows.perfetto.json`. Проверка версии 59.1 также загрузила файл через CLI и прочитала строки таблицы `slice` по функции и ожиданиям.

```powershell
& $traceProcessor query build/q/wpr-check/analysis/windows.perfetto.json `
    "select name, count(*), sum(dur) from slice group by name"
```

В Speedscope выберите `cpu.speedscope.json` как локальный профиль. Экспорт прошёл валидацию по официальной схеме Speedscope 1.25.0. [Форматы Perfetto](https://perfetto.dev/docs/getting-started/other-formats) · [Формат Speedscope](https://github.com/jlfwong/speedscope/wiki/Importing-from-custom-sources)

## VTune и AMD uProf

VTune выбирается по пути к установленному CLI. Квалификация 2026.4 прошла на программном CPU sampling и связала `almond_profile_hot_loop` с `workload.cpp`. Отчёт сохраняет точную конфигурацию, версию и данные горячей точки.

Сценарии исходного прогона сохранены в истории Git. [verify_profiling.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_profiling.py)

AMD uProf остаётся открытой квалификацией. Для проверки EBP и IBS нужна доступная станция с поддерживаемым AMD CPU, совместимыми PDB и установленным uProf. Профиль должен вернуть доступные события для этой системы. На Windows uProf 6.0 документирует ограничение EBP и IBS при включённом Hyper-V. [AMD uProf 6.0](https://docs.amd.com/r/en-US/63856-uProf-release-notes/CPU-Profiling)

## Tracy

`tracy=True` у тестового Conan-приложения добавляет TracyClient 0.14.1 и меняет `package_id`. Вариант по умолчанию собирается без этой зависимости. Инструментированная сборка подключается по loopback и включает зоны, отслеживание кадров, аллокаций и блокировок. На одном входе совпадают результаты обоих EXE.

### Пример записи Tracy

Сценарии исходного прогона сохранены в истории Git. [verify_tracy.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_tracy.py)

Скрипт получает точные число и длительности зон из `tracy-csvexport`, связывает трассу с Conan-пакетом и PDB и сравнивает длительности одной нагрузки в обычном режиме, без подключённого сборщика и во время записи. Опция `--inspector` принимает локальный `inspect-tracy`, собранный с `TracyServer` 0.14.1. В проверенной трассе 128 кадров, 256 зон, 256 пар аллокация–освобождение и 768 событий блокировки. В этой конфигурации число переключений в Tracy составило ноль. Ожидания и переключения для Windows подтверждены трассой WPR. Оценка накладных расходов относится к этому примеру и данной конфигурации.

### Пример сборки считывателя

Для отдельной сборки считывателя укажите исходники Tracy в `TRACY_SOURCE` при конфигурации `examples/profiling/tracy`. Зависимости считывателя загружаются механизмом самого Tracy. Сборка подготавливает PPQSort 1.0.6 в своём кеше и адаптирует два штатных исправления Tracy к этому выпуску. `PPQSORT_ARCHIVE` принимает уже скачанный архив с проверяемым SHA‑256. [Архив PPQSort](https://github.com/GabTux/PPQSort/releases/tag/v1.0.6)

```powershell
cmake -S examples/profiling/tracy -B build/q/tracy-inspector -G "Visual Studio 18 2026" -A x64 `
    "-DTRACY_SOURCE=$tracySource" -DNO_LTO=ON -DNO_ISA_EXTENSIONS=ON
cmake --build build/q/tracy-inspector --config Release
```

## Ограничения

CPU sampling, события планировщика и интервалы GPU измеряются разными источниками. Подбирайте источники по нагрузке и сохраняйте EXE и PDB, на которых записали трассу. Данные квалификации относятся к тестовому процессу и перечисленным режимам WPR, VTune и Tracy. [Открытые проверки, включая AMD uProf](../qualification/open-qualification.md)
