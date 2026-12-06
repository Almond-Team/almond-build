# Дополнительная диагностика Windows

## Введение

Квалификационные исходники находятся в `examples/qualification/analysis` и `examples/qualification/optional`. Блокирующие проверки clang-tidy — сужение, умножение до расширения и Clang Static Analyzer. Диагностики указателей, выравнивания, SIMD, readability и cppcoreguidelines доступны в отчёте. Локальное исключение содержит конкретную проверку и причину.

## Статический анализ

| Инструмент | Проверка на тестовом примере |
|---|---|
| MSVC `/analyze` | C6001 в SARIF с версией компилятора и toolset |
| Clang Static Analyzer 23.1.0 | `core.uninitialized.UndefReturn` в отдельном SARIF |
| cppcheck 2.22.0 | Неинициализированное значение, сдвиг на ширину типа, подозрительное приведение и расширение результата уже после умножения |
| IWYU 0.27 | Предложил убрать лишний `<vector>` из проверочного заголовка. PCM закреплённой версии Clang 23.1.0 отклонён из-за другого идентификатора сборки. С PCM от точно той же сборки Clang 23.1.6 анализ завершился, но предложил `#include "partition.cppm"` вместо существующего импорта. Для модулей рекомендации требуют ручной проверки |
| PVS-Studio | `pvs-discovery` сообщает о найденном CLI, недоступном пути и отсутствии явно указанного файла лицензии. Проверка факта запуска лицензируемого анализатора проводится отдельно |

Cppcheck подготовлен из официального Windows MSI 2.22.0, SHA‑256 `3929162bab7e71d1b9b18708ec054fb0188bfc8ea1660979ed95837f5a9f547b`. Режим `msiexec /a` извлекает файлы в кеш проекта. Для IWYU использованы пакеты MSYS2 clang64 0.27 и совместимые библиотеки Clang/LLVM 23.1.6, извлечённые в тот же кеш. Оба инструмента выбираются путём к EXE. [Cppcheck 2.22.0](https://github.com/danmar/cppcheck/releases/tag/2.22.0) · [IWYU в MSYS2](https://packages.msys2.org/packages/mingw-w64-clang-x86_64-include-what-you-use)

### Примеры запуска анализаторов

```powershell
python -B tests/qualification/verify_analysis.py --tool tidy --work build/q/tidy-check
python -B tests/qualification/verify_analysis.py --tool standalone --cppcheck $cppcheck --work build/q/standalone-check
python -B tests/qualification/verify_analysis.py --tool iwyu --iwyu $iwyu --work build/q/iwyu-check
python -B tests/qualification/verify_analysis.py --tool pvs-discovery --pvs-studio $pvsCli `
    --pvs-license-file $pvsLicense --work build/q/pvs-check
```

### Ручной захват CodeQL

Сценарий предназначен для локальной базы CodeQL. Для выпуска Almond Build под собственной некоммерческой лицензией подтвердите право использования CodeQL CLI по отдельным условиям GitHub перед запуском. [Лицензирование Almond Build и CodeQL](../reference/licensing.md#право-использования-codeql) · [Ручная сборка для CodeQL](https://docs.github.com/en/code-security/codeql-cli/codeql-cli-manual/database-create)

Подготовьте копию `examples/qualification/benchmarking` в новом каталоге `$fixture` и добавьте в неё `xmake/rules/benchmark.lua`. В выбранном `CONAN_HOME` экспортируйте `conan/almond-build` и заполните кеш под `$profile` командой `conan install` с Conan lock и `--build=missing`. Сборка для захвата использует подготовленные пакеты и компилирует `operation_benchmarks.cpp`. Сохраните тот же профиль и строку запуска с локальной базой.

```powershell
$build = 'conan build "{0}" -of "{0}" -pr:h "{1}/host.profile" -pr:b "{1}/build.profile" --lockfile "{0}/conan.lock" --no-remote --build=never' -f $fixture,$profile
& $codeql database create "$fixture/codeql-db" --language=c-cpp --build-mode=manual `
    "--source-root=$fixture" "--command=$build"
```

Проверка квалификации должна сопоставить список реально скомпилированных единиц трансляции из лога Xmake с `operation_benchmarks.cpp` в локальной базе. Можно начать с запроса `import cpp from File f where f.getBaseName() = "operation_benchmarks.cpp" select f`. Запуск CodeQL и сопоставление базы остаются открытыми.

## Проблемы с памятью

Проверочный процесс содержит удерживаемую аллокацию 128 КиБ, печатает PID и умеет ждать между двумя снимками с `--snapshots`. CRT Debug Heap подтверждает рост через `_CrtMemCheckpoint` и `_CrtMemDifference`. Переносимый CDB из Debugging Tools 10.0.26100.9457 загрузил соответствующий PDB и разрешил `main`. В том же комплекте доступны классический WinDbg, GFlags и UMDH. Dr. Memory 2.6.0 запустился из официального x64 ZIP и вывел версию. [Dr. Memory 2.6.0](https://github.com/DynamoRIO/drmemory/releases/tag/release_2.6.0)

Debugging Tools извлекаются в `build/tools/` из подписанного официального SDK. Режим подготовки `winsdksetup.exe /layout <каталог> /features OptionId.WindowsDesktopDebuggers` загружает пакет. `msiexec /a` извлекает подписанный x64 MSI с DLL. Вариант установки компонента через тот же официальный инсталлятор применяется по выбору пользователя. [Debugging Tools](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/debugger-download-tools) · [Режим извлечения SDK](https://learn.microsoft.com/en-us/gaming/gdk/docs/gdk-dev/console-dev/usingwithoutinstall/extract-setup-payload)

### Пример проверки памяти

```powershell
python -B tests/qualification/verify_heap.py --work build/q/heap-check --appverif "$env:WINDIR/System32/appverif.exe" `
    --gflags "$debuggers/gflags.exe" --cdb "$debuggers/cdb.exe" --umdh "$umdhTools/umdh.exe"
```

Скрипт настраивает Application Verifier, полный PageHeap и UST по имени собственного уникального EXE. До включения он проверяет отсутствие ключа IFEO для этого имени. После запуска или ошибки возвращает исходное состояние и записывает снимки до, во время и после проверки. UMDH из Windows 11 SDK воспроизвёл документированный дефект с сообщением о переполнении базы. Переносимый UMDH из Windows 10 SDK 10.0.19041.5609 сохранил оба снимка и разницу в 131124 байта с учётом метаданных CRT. В разнице указаны совпадающий PDB и строка `heap_growth.cpp`. [Дефект UMDH](https://learn.microsoft.com/en-us/troubleshoot/windows/win32/umdh-windows-11-sdk-not-work-fine)

### Ручное измерение Visual Studio

Для Visual Studio Memory Usage укажите в параметрах отладки локального C++-проекта EXE из `heap.json` и аргументы `--snapshot-gates "<абсолютный путь к новому каталогу>"`. Оставьте PDB рядом с EXE. Запустите процесс под отладчиком и включите Heap Profiling на вкладке Memory Usage панели Diagnostic Tools. Если Visual Studio запрашивает перезапуск, повторите запуск до первого снимка. [Visual Studio Memory Usage](https://learn.microsoft.com/en-us/visualstudio/profiling/memory-usage)

1. Дождитесь записи `baseline` в `fixture.log` и сделайте первый снимок.
2. Создайте пустой `grow.ready` в том же каталоге. При появлении `growth=131072` сделайте второй снимок.
3. Откройте второй снимок, выберите первый как базу сравнения и раскройте стек до `main`. После просмотра создайте `finish.ready`, чтобы EXE освободил память и завершился. Каждая контрольная точка ждёт до десяти минут.

В Visual Studio 18.12.12412.261 на том же EXE и PDB зафиксировано три дополнительных выделения и рост нативной кучи на 131 525 байт. На стек с символом `main` пришлось 131 165 байт. Величины включают служебные выделения, которые видит каждый профилировщик. Наблюдения из IDE сохранены в `build/q/left-vs-memory/visual-studio-memory.json`.

## Тестовые библиотеки и fuzzing

`tests/qualification/verify_optional.py --probe <вариант>` использует общую lock-резолюцию для отдельных Conan-графов. `base` собирается без необязательных host-пакетов. RapidCheck повторяет все 32 сгенерированных значения при том же seed. Catch2 сохраняет JUnit, snitch сохраняет XML формата Catch2. Workflow `windows-optional-tests.yml` запускает независимые задания для базового, Catch2 и snitch вариантов.

Trompeloeil проверяет контракт через явный mock-класс и ожидаемый вызов. FakeIt подходит для подмены простого виртуального интерфейса без объявления отдельного mock-класса. Проверенный пример у обоих ожидает один вызов с заданным параметром и использует результат в вычислении.

`python -B tests/qualification/verify_fuzz.py --work build/q/fuzz-check` собирает собственный численный тест через clang-cl, ASan, libFuzzer и `/MD`. Прогон ограничен количеством итераций и временем. Контрольная ошибка включается только для тестового примера. Найденный однобайтовый вход, команда воспроизведения, хеш EXE и идентичность PDB записываются в отчёт.

### Результаты FuzzTest

FuzzTest 2026-06-29 проверен на Windows x64 в отдельном примере с GoogleTest и C++20.

| Компилятор | Режим | Результат |
|---|---|---|
| MSVC 19.52 | Обычный GoogleTest | CMake останавливается с `Compiler MSVC is not supported` |
| clang-cl 23.1.0 | Обычный GoogleTest | `Qualification.SquareIsNonnegative` прошёл. В пробной сборке отключены только ошибки по устаревшим атрибутам Abseil и объявлениям GoogleTest |
| clang-cl 23.1.0 | FuzzTest с покрытием | Самостоятельная квалификация для `FUZZTEST_FUZZING_MODE=ON` |

В режиме с покрытием проект использует флаги Clang SanitizerCoverage `inline-8bit-counters` и `trace-cmp` вместе с ASan. [Проверка компилятора](https://github.com/google/fuzztest/blob/2026-06-29/CMakeLists.txt#L23-L36) · [Флаги FuzzTest](https://github.com/google/fuzztest/blob/2026-06-29/cmake/FuzzTestFlagSetup.cmake)

## Ограничения

Результат обнаружения PVS-Studio говорит о доступности его установки. Для квалификации анализатора нужен запуск с подходящей лицензией. Для CodeQL отдельно подтверждаются право использования и охват скомпилированных единиц трансляции.

WinAFL остаётся отдельной возможностью для собственного Windows-компонента с детерминированным вычислительным входом. Перед включением требуется подтвердить работу выбранного инструментирования на версии Windows и архитектуре потребителя, повторный запуск чистых итераций и ограничение длительности. Базовые тесты используют libFuzzer. [WinAFL](https://github.com/googleprojectzero/winafl)
