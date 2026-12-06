# Санитайзеры и покрытие на Windows x64

## Введение

[Квалификационный пример](../../examples/qualification/instrumentation/consumer/main.cpp) запускает один набор контрольных сценариев через Xmake и Bazel. Оба сборщика получают один Conan-граф. Общая библиотека содержит два независимых контрольных вызова, а внешняя библиотека примера подключается как отдельный пакет.

## Профили и границы

| Режим | Компилятор | Профиль и runtime |
| --- | --- | --- |
| `asan` | MSVC | `Debug`, `/MDd` в CI, ASan из выбранного toolset. Используются PDB и `/INCREMENTAL:NO`. Унаследованные `/RTC` и `/ZI` удаляются из флагов Xmake. |
| `asan` | clang-cl | `RelWithDebInfo`, `/MD` в CI, ASan DLL и thunk из выбранного LLVM. |
| `ubsan` | clang-cl | `RelWithDebInfo`, `/MT`. C++-библиотека standalone UBSan из закреплённой поставки LLVM требует статического release CRT. |
| `asan-ubsan` | clang-cl | `RelWithDebInfo`, `/MT` для проверки кеша на C++20 и `/MD` для C++23 в CI. Контроли ASan и UBSan выполняются в разных процессах. |
| `coverage` | clang-cl | `RelWithDebInfo`, `/MD` в CI, инструменты и библиотека профилирования из выбранного LLVM. |

Профили clang-cl с ASan используют release CRT, поскольку закреплённый драйвер отклоняет отладочный CRT с ASan. MSan, TSan, LSan, HWASan, DFSan и TySan явно отклоняются на текущих Windows x64 toolchain с указанием выбранного компилятора. [MSVC ASan](https://learn.microsoft.com/en-us/cpp/sanitizers/asan) · [Runtime clang-cl](https://clang.llvm.org/docs/UsersManual.html#finding-clang-runtime-libraries)

### Граница инструментирования Conan

Режим задаётся в Conan host-профиле. Флаги получает верхний рецепт и пакеты, явно включённые через `--instrument-package ИМЯ`. Добавляйте пакеты с рецептами, которые применяют флаги Conan в своих действиях сборки. Для указанных пакетов `user.almond:instrumentation` входит в `package_id`. Build-профиль и исключённые пакеты сохраняют свои базовые настройки. В `instrumentation.json` записаны точные Conan references, package ID и применённый режим. Заголовки стороннего пакета могут компилироваться в инструментированном потребителе, даже если его архив собран в базовом режиме. [Модель Conan package ID](https://docs.conan.io/2/reference/conanfile/methods/package_id.html)

## Запуск и символы

Из корня репозитория с Python из окружения Conan выполните следующий сценарий. Используйте новый короткий каталог `--work` для каждого прогона.

```powershell
$python = (Get-Command python.exe).Source
$llvm = Split-Path (Get-Command clang-cl.exe).Source
$profile = & $python -B scripts/doctor.py --toolchain-only --write-profiles --profile-dir build/q/p `
    --compiler clang-cl --cppstd 20 --mode asan-ubsan --runtime static `
    --instrument-package almond-qual-diagnostics | ConvertFrom-Json
& $python -B tests/qualification/verify_instrumentation.py --work build/q/instr `
    --profile-dir $profile.profiles.directory --llvm $llvm --check-cache
```

Для отдельного режима измените `--mode` и `--compiler` по таблице. `--check-cache` на clang-cl с `/MT` проверяет обычную сборку, ASan, UBSan и ASan+UBSan при одинаковых остальных настройках. Сначала запросы `--build=never` подтверждают отсутствие нужного бинарника при заполненном обычном кеше. После сборки выбранных вариантов все четыре пакета повторно разрешаются из одного Conan home.

### Результаты и символизация

В `report/xmake/` и `report/bazel/` лежат журналы контрольных запусков и пары EXE/PDB в `symbols/`. Проверка сверяет GUID и Age в CodeView и PDB и требует номер строки в отчёте санитайзера. Для повторной символизации сохраните PDB рядом с соответствующим EXE и используйте `llvm-symbolizer` из LLVM, которым выбран инструментальный профиль. Генераторы решений добавляют путь к runtime ASan в окружение отладчика. [Генерация решений](solutions.md)

## Сбор и экспорт покрытия

Запустите те же команды с `--compiler clang-cl --mode coverage --runtime dynamic`, новым `--work` и без `--check-cache`. Каждый тестовый процесс пишет собственный файл через `LLVM_PROFILE_FILE` с подстановкой `%p`. Входная ведомость фиксирует конфигурацию, SHA-256 бинарника и сырых профилей. Объединение проверяет пригодность входов через `llvm-profdata` и передаёт результат тому же бинарнику через `llvm-cov`. Профили от другого EXE или IR-инструментирования для PGO отклоняются с указанием причины. [Source-based coverage в LLVM](https://clang.llvm.org/docs/SourceBasedCodeCoverage.html)

В `report/{xmake,bazel}/coverage/coverage.json` сохраняются счётчики строк, функций и правила исключения. Проверка требует покрытия обеих веток примера и исключения внешнего `external/coefficient.hpp`. Повторный экспорт выполняется с теми же EXE и ведомостью входов.

### Пример повторного экспорта

```powershell
& $python -B scripts/llvm_coverage.py --selection $profile.profiles.selection `
    --binary build/q/instr-cov/report/xmake/symbols/diagnostics.exe `
    --profile build/q/instr-cov/report/xmake/raw/coverage-inputs.json `
    --exclude '(^|[/\\])external[/\\]coefficient\.hpp$' --output build/q/instr-export
```

[Windows CI](../../.github/workflows/windows-instrumentation.yml) запускает обе сборки в каждой ячейке, сохраняет Conan-граф, флаги, PDB и результаты проверок. В строке `asan-ubsan` с C++20 также выполняется проверка совместного кеша.

## Квалификация санитайзеров на Linux

Проверки 18.10 и 18.11 выполнены в изолированных гостях Debian 12 под QEMU. В госте x86_64 использованы Conan 2.34.0 и Clang 22.1.8 с соответствующим `compiler-rt`. В госте AArch64 использованы ядро 6.1 с tagged-address ABI, Clang и LLD 16.0.6. [Подготовка гостевых систем и копирование отчётов](../development/debian-qualification.md)

| Проверка | Цель | Контрольный результат |
| --- | --- | --- |
| MSan | Linux x86_64 | Чтение неинициализированного значения |
| TSan | Linux x86_64 | Гонка двух потоков при записи |
| LSan | Linux x86_64 | Утечка 12 345 байт |
| DFSan | Linux x86_64 | Метка 1 сохранилась после вычисления значения 21 |
| TySan | Linux x86_64 | Диагностика нарушения правил type aliasing |
| HWASan | Linux AArch64 | `tag-mismatch` при чтении освобождённой памяти |

Тестовый Conan-рецепт включает режим инструментирования в `package_id` как опцию. При заполненном обычном кеше каждая из трёх проверок `--build=never` сначала обнаруживает отсутствующий бинарник. После `conan create` тот же запрос разрешает нужную конфигурацию из кеша. Скрипт проверяет экспорт `almond_sanitizer_probe` из упакованной ELF-библиотеки, запуск её потребителя и разные идентификаторы всех четырёх вариантов.

### Воспроизведение в Debian

Запускайте проверки из корня репозитория в соответствующем госте. Используйте свежие каталоги `--work` и Python из окружения Conan для первой команды.

```bash
python3 -B tests/qualification/verify_linux_sanitizers.py --clang clang++-22 --work build/q/linux-packages
python3 -B tests/qualification/verify_linux_extended_sanitizers.py --clang clang++-22 --mode dataflow --mode type --work build/q/linux-x64
python3 -B tests/qualification/verify_linux_extended_sanitizers.py --clang clang++-16 --linker ld.lld-16 --mode hwaddress --work build/q/linux-arm64
```

### Ограничения тулчейна и ABI

Для HWASan связка Clang 16 и GNU ld на этом Debian дала `SIGILL` в начале `main`. Замена линковщика на LLD 16 дала успешный контрольный запуск и отчёт `tag-mismatch`. В госте x86_64 HWASan сообщил об отсутствии нужного tagged-address ABI. JSON-отчёты сохраняют цель, версию Clang, архив runtime и его SHA-256. [HWASan](https://clang.llvm.org/docs/HardwareAssistedAddressSanitizer.html) · [DFSan](https://clang.llvm.org/docs/DataFlowSanitizer.html) · [TySan](https://clang.llvm.org/docs/TypeSanitizer.html)
