# Санитайзеры и покрытие на Windows x64

## Введение

[Квалификационный пример](../../examples/instrumentation/consumer/main.cpp) запускает один набор контрольных сценариев через Xmake и Bazel. Оба сборщика получают один Conan-граф. Общая библиотека содержит два независимых контрольных вызова, а внешняя библиотека примера подключается как отдельный пакет.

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

Для рабочего проекта с профилем clang-cl и тестовой целью `probe` запустите санитайзер. Укажите `--instrument-package` для каждой Conan host-зависимости, которой нужны флаги инструментирования.

```powershell
almond test sanitize --kind asan --backend xmake --profile debug --target probe --build-missing --instrument-package my-library
```

Выберите release CRT для clang-cl ASan. Используйте `--` для передачи аргументов тестовой программе. В отчёте сохраняются путь к журналу, код завершения и конфигурация выбранной цели.

## Сбор и экспорт покрытия

```powershell
$build = almond test coverage build --backend xmake --profile release --target probe --build-missing | ConvertFrom-Json
$run = almond test coverage run --profile release --binary $build.coverage_binary --output build/cov/raw | ConvertFrom-Json
almond test coverage report --binary $build.coverage_binary --profile $run.manifest --output build/cov/report
```

Для нескольких запусков передайте по `--profile <manifest>` для каждого результата. Отчёт проверяет хеш фактического бинарника и привязывает LLVM-профиль к тому же EXE. [Справочник test](../reference/cli.md#test) · [Матрица Windows](../../.github/workflows/windows-instrumentation.yml)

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

Команды исторического прогона и параметры гостевых сред приведены в [отчёте Debian](../development/debian-qualification.md).

### Ограничения тулчейна и ABI

Для HWASan связка Clang 16 и GNU ld на этом Debian дала `SIGILL` в начале `main`. Замена линковщика на LLD 16 дала успешный контрольный запуск и отчёт `tag-mismatch`. В госте x86_64 HWASan сообщил об отсутствии нужного tagged-address ABI. JSON-отчёты сохраняют цель, версию Clang, архив runtime и его SHA-256. [HWASan](https://clang.llvm.org/docs/HardwareAssistedAddressSanitizer.html) · [DFSan](https://clang.llvm.org/docs/DataFlowSanitizer.html) · [TySan](https://clang.llvm.org/docs/TypeSanitizer.html)
