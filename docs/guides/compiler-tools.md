# Кеширование и диагностика компиляции

## Введение

Квалификация использует тестовые цели в `examples/qualification/compiler-tools`, DLL из [тестового релиза](../qualification/release-qualification.md) и численный эталон из `examples/qualification/simd`. Отчёты и выходы компилятора записываются под переданным `--work`.

## Кеши компиляции

`sccache` 0.20.1 и `ccache` 4.14.4 можно подготовить по отдельности. `--prepare` разрешает получить закреплённый Windows x64 ZIP. Манифест проверяет SHA-256 архива и извлечённого EXE. Без этого флага используются существующие кеш или совместимая установка. `--tool sccache=ПУТЬ` и `--tool ccache=ПУТЬ` задают установленный экземпляр соответствующей версии.

### Пример запуска

```powershell
python -B tests/qualification/verify_compile_cache.py sccache --prepare --work build/q/compile-sccache
python -B tests/qualification/verify_compile_cache.py ccache --prepare --work build/q/compile-ccache
```

### Проверенные результаты

Для обычного clang-cl 23.1.0 C++20 Debug с `/MDd /Z7` оба кеша показали miss, hit и новый miss после изменения тестового файла. Повторная компиляция восстановила тот же объект. Изменённый EXE вывел `compile_probe=44` вместо `42`. Каждый самостоятельный линк создал PDB с GUID и Age соответствующего EXE.

`sccache` с clang-cl восстановил из кеша PCM и оба объекта. После правки интерфейса обе команды дали miss и новый EXE вывел `cache_probe=43`. Для этого пути нужны прямые флаги `-x c++-module`, `-fmodule-output` и `-fmodule-file`, использованные в тесте. В MSVC тестовые команды IFC сработали через реальный компилятор во всех фазах с нулём hits и misses.

`ccache` передал компиляцию интерфейса реальному clang-cl с причиной `unsupported_source_language`. В прогоне с модулем один hit пришёлся на импортирующую единицу трансляции, а PCM был создан заново. Полный путь с именованными модулями для ccache остаётся неквалифицированным. [Документация sccache](https://github.com/mozilla/sccache/tree/v0.20.1) · [Руководство ccache](https://ccache.dev/manual/4.14.4.html)

Кеши подключаются явно. Квалификатор использует отдельный каталог хранения и отдельную сессию sccache. Результат `cache.json` фиксирует версию и происхождение инструмента, счётчики, хеши объектов и идентичность PDB.

## Время компиляции

Добавьте правило `almond.compile_trace` из `xmake/rules/compile_trace.lua` к нужным целям. При конфигурации Xmake передайте `--almond_trace_target=имя_цели`. Clang помещает JSON рядом с объектом выбранной цели. На этой цели правило отключает встроенный кеш Xmake, поскольку для записи трассы компилятор должен запуститься.

### Пример запуска

```powershell
python -B tests/qualification/verify_compiler_tools.py --work build/q/compile-trace trace --trace-processor build/tools/perfetto/59.1/windows-amd64/trace_processor_shell.exe
python -B tests/qualification/verify_compiler_tools.py --work build/q/compile-insights build-insights
```

### Проверенные результаты

Тест Xmake собирает `compile_probe` и `independent`. Perfetto 59.1 читает интервал `OptModule` для `compile_probe.cpp`. В `compile-probe.perfetto.json` сохранены события компиляции. При экспорте отброшены только пустые имена потоков, вызывающие ошибку чтения метаданных в Perfetto. Оригинальный JSON Clang остаётся рядом с объектом. [Форматы Perfetto](https://perfetto.dev/docs/getting-started/other-formats)

Команда `build-insights` запускает отдельную сессию `vcperf /start /noadmin /level3` и останавливает её после компиляции. В `msvc-compile.json` зафиксирована компиляция `cache_probe.cppm` с длительностью события. Хеш выпущенного IFC записан в `build-insights.json`. Для WPA доступен `msvc-compile.etl`. [Команды vcperf](https://learn.microsoft.com/en-us/cpp/build-insights/reference/vcperf-commands)

## Windows DLL, PDB и LLDB

### Пример запуска

```powershell
python -B tests/qualification/verify_compiler_tools.py --work build/q/compile-pe pe --release build/q/r17d/release
python -B tests/qualification/verify_compiler_tools.py --work build/q/compile-lldb lldb
```

В этих командах `$dll` указывает на `almond_release_fixture.dll` в runtime, `$lib` на её импортную библиотеку из Conan-архива, а `$pdb` на отдельный PDB из `symbols.zip`.

```powershell
llvm-objdump -d --no-show-raw-insn --x86-asm-syntax=intel $dll
llvm-readobj --coff-imports $dll
llvm-nm --defined-only $lib
llvm-size --format=sysv $dll
llvm-mca -mtriple=x86_64-pc-windows-msvc -mcpu=skylake -iterations=100 build/q/compile-pe/weighted-sum-prologue.s
llvm-pdbutil dump -summary $pdb
llvm-readobj --coff-debug-directory $dll
```

### Проверенные результаты

Тест подтверждает `movss` в `weighted_sum`, импорт `openblas.dll!cblas_sdot` и символ импорта `weighted_sum` в `.lib`. Секция `.text` заняла 4200 байт. `llvm-mca` оценил 13 инструкций подготовки аргументов до первого вызова в 6 циклов на блок для модели Skylake. GUID и Age из PDB совпали с CodeView-записью DLL. [LLVM Machine Code Analyzer](https://llvm.org/docs/CommandGuide/llvm-mca.html)

LLDB 23.1.0 остановился на строке `compile_probe.cpp` в функции `almond_tool_probe`. В кадре отобразилось `value = 37`, после продолжения программа вывела `compile_probe=42`. `--python-dir` позволяет указать каталог с совместимой `python3.dll`, добавляемый в `PATH` дочернего процесса LLDB. По умолчанию используется каталог базовой установки Python, которой запущен скрипт.

## LLVM IR и AST

### Пример запуска

```powershell
python -B tests/qualification/verify_future_tools.py --work build/q/compile-ir ir --llvm-sdk build/tools/llvm-sdk/23.1.6/clang+llvm-23.1.6-x86_64-pc-windows-msvc
```

### Проверенные результаты

Для прогона использован отдельный LLVM SDK 23.1.6 для Windows x64. SHA-256 архива `tar.zst` — `7623f582089983c1cb51030cf1996514b19464e5669099571b399e8543770155`. [Релиз LLVM](https://github.com/llvm/llvm-project/releases/tag/llvmorg-23.1.6)

1. `clang -S -emit-llvm` сформировал IR тестового ядра. `opt -passes=mem2reg,instcombine,simplifycfg` убрал `alloca` и заменил умножение на два сдвигом.
2. `llc -filetype=obj` сформировал COFF AMD64 с определённым символом `almond_codegen`.
3. `clang-query` нашёл одно определение `almond_codegen` в AST через LibTooling. Для отдельной C++-утилиты нужны заголовки и библиотеки LibTooling и CMake-конфигурации совпадающих LLVM и Clang. [LibTooling](https://clang.llvm.org/docs/LibTooling.html)
4. Для проверки MLIR нужен LLVM/MLIR SDK одной версии и вычислительный сценарий с поэтапным понижением IR. В архиве проверки отсутствуют `mlir-opt` и `MLIRConfig.cmake`. [Документация MLIR](https://mlir.llvm.org/docs/)

## Новые платформы и стандартный SIMD

```powershell
python -B tests/qualification/verify_future_tools.py --work build/q/compile-sanitizers sanitizer-availability
python -B tests/qualification/verify_future_tools.py --work build/q/compile-std-simd std-simd --gcc build/tools/gcc-simd/16.2.0/mingw64/bin/g++.exe
```

### Границы новых платформ

Linux workspace (18.9) зависит от решения о поддержке Linux продуктом. На проверенной машине WSL не содержит дистрибутива.

На `x86_64-pc-windows-msvc` Clang 23.1.0 отклонил `memory`, `thread`, `leak`, `hwaddress`, `dataflow` и `type`. В его каталоге `compiler-rt` для Windows отсутствуют соответствующие runtime. Задачи 18.10 и 18.11 квалифицированы в отдельных гостях Debian x86_64 и AArch64. Команды, версии и результаты записаны в [квалификации Linux-санитайзеров](instrumentation.md#квалификация-санитайзеров-на-linux).

Для 18.12 использован отдельный WinLibs GCC 16.2.0 x64 UCRT. SHA-256 архива без LLVM — `db014a73b71907c6c778fd1c938056cddcae9023f89f8dfff7783d9e45baf975`. `std::simd::vec<uint32_t>` с шириной четыре совпал со скалярным эталоном во всех 18 случаях, включая хвост и смещение на один элемент. При отключённой автовекторизации получены инструкции `psubd` и `pmuludq` базового SSE2. [Релиз WinLibs](https://github.com/brechtsanders/winlibs_mingw/releases/tag/16.2.0posix-23.1.3-14.0.0-ucrt-r3)

В этой сборке GCC API доступен при `-std=c++26`, а `__cpp_lib_simd` отсутствует. Проверка использует компиляцию конкретного API. Установленный MSVC STL для MSVC и clang-cl не содержит заголовка `<simd>` в экспериментальных режимах. Базовые профили сохраняют C++20 и C++23. [Поддержка C++26 в GCC 16](https://gcc.gnu.org/gcc-16/changes.html) · [Статус SIMD в MSVC STL](https://github.com/microsoft/STL/issues/5141)

## Ограничения

Поддержка кеширования модулей зависит от драйвера, формата IFC или PCM и точного способа компиляции. Для трассировки запускайте компилятор с отключённым кешем. Совместимость символов проверяйте по паре из одного линка. Отдельные пробы GCC и LLVM SDK относятся к обозначенным версиям и режимам, список оставшихся проверок приведён в отчёте. [Открытая квалификация](../qualification/open-qualification.md)
