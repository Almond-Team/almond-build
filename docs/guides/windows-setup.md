# Подготовка Windows x64

## Требования

Для потребительского проекта начните с установки Rust CLI и доступного Conan 2. Установите MSVC и Windows SDK, а для профиля clang-cl добавьте LLVM с ABI MSVC. `almond env doctor` показывает доступность инструментов для выбранного профиля. Ниже приведена также подготовка низкоуровневых инструментов из checkout. [Установка и первый проект](cli.md#установка) · [Выбор инструментов в Lua](../reference/almond-lua.md#инструменты-и-локальные-настройки)

Понадобятся PowerShell, Python 3.11 или новее, Conan из локального Python-окружения, Visual Studio с MSVC x64 и Windows SDK, а также LLVM с clang-cl. Версии квалификационного примера заданы в `windows-tools.json`. [Расположение манифеста](../development/setup.md#расположение-ресурсов) Доступные нативные проверки перечислены в [матрице Windows](../qualification/windows-qualification.md).

## Пример подготовки профилей

Из корня рабочей копии подготовьте инструменты и запишите отдельные host/build-профили. Если нужен конкретный Python, укажите полный путь в переменной `$python`.

```powershell
$python = (Get-Command python.exe).Source
$tools = & ./scripts/bootstrap.ps1 -Python $python | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Windows environment preparation failed' }
$prepared = & $python -B tools/doctor.py --toolchain-only --write-profiles `
    --compiler msvc --cppstd 23 --mode release-debug-info | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Profile generation failed' }
& $tools.tools.conan.path profile show `
    -pr:h $prepared.profiles.host -pr:b $prepared.profiles.build
& $python -B tests/qualification/verify_windows.py --compiler msvc --cppstd 23 --mode release-debug-info
```

## Выбор инструментов и offline

`bootstrap.ps1` использует совместимые Conan и Xmake из системы. Для Bazel сначала проверяется установленный `bazel.exe`. Если он совпадает с закреплённым релизом, используется он. Иначе подготовку и запуск выполняет совместимый Bazelisk, в том числе при установке под именем `bazel.exe`. Bootstrap и `doctor.py` показывают выбор в поле `bazel_command`.

При запуске через Bazelisk используется кеш из `BAZELISK_HOME_WINDOWS` или `BAZELISK_HOME`, по умолчанию `build/tools/bazelisk-home`. Bazelisk получает закреплённую версию, а bootstrap проверяет SHA-256. Для запуска с тем же выбором и настройками передайте аргументы Bazel через общий скрипт. [Bazelisk](https://github.com/bazelbuild/bazelisk/blob/v1.31.0/README.md)

```powershell
& $python -B scripts/bazel.py -- --version
```

Для подготовки без сети используйте `-Offline` или `scripts/bazel.py --offline -- --version`. Общий каталог управляемых средств можно указать через `-CacheDir`. Параметр `-Tool 'conan=C:\path\to\conan.cmd'` выбирает установку явно. Для Bazel можно указать `-Tool 'bazel=C:\path\to\bazel.exe'` или `-Tool 'bazelisk=C:\path\to\bazelisk.exe'`.

## Тулчейн и выходные файлы

`doctor.py` показывает версию, путь и происхождение инструментов. `sdk.runner_image` добавляется, если агент сообщает `ImageOS`. Параметры `--vs-root`, `--clang-cl` и `--sdk-root` выбирают установку. Несовместимая версия SDK приводит к ошибке до генерации профилей. `--compiler clang-cl` выбирает альтернативный host-профиль. Build-профиль остаётся отдельным MSVC Release для инструментов, выполняемых на машине сборки.

Режимы `debug`, `release-debug-info` и `release` задают настройки Conan, компилятора и линкера. Параметр `--runtime static` выбирает статический CRT. Профили пишутся в `build/conan/<идентификатор>/`. Идентификатор различает компилятор, C++ standard, режим, CRT и выбранные версии инструментов.

## Границы проверки

Проверочный пример компилируется, связывается и запускается отдельно. Для `release-debug-info` он сравнивает GUID и Age PDB с EXE и проверяет параметры оптимизированной линковки. Для этого режима нужны `llvm-readobj` и `llvm-pdbutil` из того же комплекта LLVM.
