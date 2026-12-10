# Almond Build

## Content

- [Overview](#overview)
- [Quick Start](#quick-start)
  - [Install](#install)
  - [Setup](#setup)
  - [Commands](#commands)
  - [Extensions](#extensions)
- [Examples](#examples)
- [Documentation](#documentation)
- [Build from source](#build-from-source)
- [License Notice](#license-notice)

## Overview

`almond-build` предоставляет общие правила, профили и инструменты сборки C++ для экосистемы Almond. Команда `almond` подготавливает тулчейн, разрешает зависимости через Conan 2, собирает проект через Xmake или Bazel и экспортирует решения для Rider и Visual Studio.

Рецепт Conan задаёт требования, `conan.lock` фиксирует версии и ревизии рецептов, а раздельные host- и build-профили описывают целевой код и инструменты машины сборки. Xmake и Bazel используют один host-граф для данной конфигурации. Bazel дополнительно фиксирует собственные модули в `MODULE.bazel.lock`. Действия в IDE используют подготовленные цели и метаданные профиля.

Almond Math использует Xmake и Conan. Bazel квалифицирован на самостоятельных примерах для будущей интеграции Almond Library. Базовый стандарт — C++20, сценарии C++23 проверяются отдельно. Матрицы указывают проверенные связки ОС, компилятора, SDK и IDE. [Дорожная карта](docs/development/implementation-roadmap.md) · [Матрица сборки и IDE](docs/qualification/build-qualification.md) · [Открытые проверки](docs/qualification/open-qualification.md)

## Quick Start

### Install

Скачайте и распакуйте `almond-windows-x64.zip`. Добавьте каталог с `almond.exe` в `PATH` и проверьте `almond --version`. На Windows нужен Microsoft Visual C++ Redistributable x64. Для сборки проектов установите Conan, MSVC и Windows SDK. Для профилей clang-cl также установите LLVM. [GitHub Releases](https://github.com/Almond-Team/almond-build/releases) · [Подготовка Windows](docs/guides/windows-setup.md)

### Setup

Из каталога, где будет создан проект, выполните в PowerShell.

```powershell
almond project init demo --backend xmake --cppstd 20 --kind app --scaffold-only
Set-Location .\demo
almond project check-lua
almond project info
```

Инициализация создаёт `almond.lua`, исходники и файлы сборки. В managed-режиме достаточно манифеста для описания переносимых целей. Например, чтобы оставить только приложение, замените манифест следующей декларацией и сохраните созданный `src/main.cpp`.

```lua
workspace "demo"
    backend "xmake"
    cppstd(20)
    solutionitems { "almond.lua" }

profile "debug"
    mode "debug"

profile "release"
    mode "release"

project "demo"
    kind "executable"
    files { "src/main.cpp" }
```

`--also-backend bazel` добавляет второй сборщик в scaffold. Для проекта с рукописными целями используйте `--native` при создании или `project adopt` для регистрации существующих файлов. [Справочник Lua](docs/reference/almond-lua.md) · [Подключение существующего проекта](docs/guides/cli-adopt.md)

### Commands

Выполните из `demo` после инициализации.

```powershell
almond build run --profile release
almond ide generate rider --solution-dir .
almond ide generate visual-studio --database build/compile_commands.json
```

| Команда | Действие |
| --- | --- |
| `almond env doctor` | Проверяет выбранный тулчейн. `almond env setup` подготавливает требуемые инструменты. |
| `almond deps sync` | Подготавливает закреплённые Conan-зависимости и метаданные сборщика. |
| `almond build project` | Подготавливает зависимости и собирает активные цели. `almond build run` собирает и запускает приложение. |
| `almond test run` | Собирает и запускает объявленные тесты выбранного профиля. |
| `almond ide generate rider` | Экспортирует решение со всеми профилями. Для Visual Studio укажите `visual-studio`. Флаг `--solution-dir .` помещает `.sln` в корень проекта. |
| `almond ide refresh`, `almond ide watch` | Повторяют сохранённый запрос экспорта вручную или при изменении файлов. |
| `almond project explain-config` | Показывает эффективные настройки и их источники. |
| `almond tools luals` | Устанавливает декларации DSL для автодополнения LuaLS. |

`almond <группа> <команда> --help` показывает синтаксис выбранной команды. [Все команды и флаги](docs/reference/cli.md) · [Пошаговое руководство по CLI](docs/guides/cli.md)

По умолчанию терминал получает читаемый вывод, а пайп или файл — JSON результата. Для версионированных событий автоматизация может явно выбрать `--format json` или `--format ndjson`. [Форматы и коды возврата](docs/reference/cli.md#форматы-результатов-и-коды-возврата)

### Extensions

Общие настройки и зависимости задаются в `almond.lua`. Для локальных путей используйте `almond.local.toml`, например `xmake_path` в секции `[tools]`. Чтобы подключить свой файл правил Xmake, объявите его в managed-манифесте. Например, для библиотеки `math`:

```lua
extension("math-codegen", {
    backend = "xmake",
    path = "extensions/xmake_codegen.lua",
    symbol = "almond.math_codegen",
    targets = { "math" },
    inputs = { "extensions/value.cpp.in" },
    outputs = { "value.cpp" },
})
```

Файл правила создаёт результат из шаблона. Также доступны макросы Bazel и хуки Conan. `almond project generate --check` сверяет декларации и управляемые файлы. [Рабочий пример правила](examples/qualification/managed-almond-math/extensions/xmake_codegen.lua) · [Рукописные расширения](docs/guides/managed-project.md#рукописные-расширения) · [Настройки инструментов](docs/reference/almond-lua.md#инструменты-и-локальные-настройки)

## Examples

Стартовый пример выше использует managed Lua. В `examples/qualification/` оставлены также нативные fixtures и примеры совместимости, которые можно использовать для проверки потребителей. Из корня checkout команда `almond qualify list` перечисляет сценарии, а `almond qualify show <сценарий>` показывает входы и параметры.

| Пример | Что можно проверить | Сценарий |
| --- | --- | --- |
| [managed-almond-math](examples/qualification/managed-almond-math) | Совместимость с managed TOML: профили, оба сборщика, Conan-компоненты и расширения. | [Справочник совместимости](docs/reference/almond-toml.md) |
| [native](examples/qualification/native), [consumer](examples/qualification/consumer), [private](examples/qualification/private) | Пакет с публичным и приватным интерфейсами, named modules и независимый потребитель Xmake. | `xmake` |
| [bazel-consumer](examples/qualification/bazel-consumer), [builtin-bazel](examples/qualification/builtin-bazel) | Потребление Conan-пакета, модули C++ и отдельная проверка нативных правил Bazel. | [Матрица сборки](docs/qualification/build-qualification.md) |
| [graph](examples/qualification/graph) | Граф Conan, зависимости в обоих контекстах и совместимость настроек сборки. | `conan-graph` |
| [testing](examples/qualification/testing), [analysis](examples/qualification/analysis), [instrumentation](examples/qualification/instrumentation) | C++-тесты, статический анализ, санитайзеры и покрытие. | `testing`, `analysis`, `instrumentation` |
| [benchmarking](examples/qualification/benchmarking), [profiling](examples/qualification/profiling), [compiler-tools](examples/qualification/compiler-tools), [optimization](examples/qualification/optimization) | Бенчмарки, трассировки, кеш компиляции, LTO и PGO. | `benchmarks`, `profiling`, `compiler-tools`, `optimization` |
| [blas](examples/qualification/blas), [vendor-blas](examples/qualification/vendor-blas), [numerical-addons](examples/qualification/numerical-addons), [numerical-hotspots](examples/qualification/numerical-hotspots), [optional](examples/qualification/optional) | Подключение численных библиотек, аллокаторов и дополнительных Conan-пакетов. | `blas`, `vendor-blas`, `numerical-addons`, `numerical-sources`, `optional` |
| [simd](examples/qualification/simd), [kernel-generation](examples/qualification/kernel-generation), [vulkan](examples/qualification/vulkan), [opencl](examples/qualification/opencl) | SIMD, генерация исходников, компиляция шейдеров и численные операции на GPU. | `simd`, `kernel-generation`, `vulkan`, `clblast` |
| [release](examples/qualification/release) | Пакет и независимый потребитель, проверка runtime, символов и состава поставки. | `release` |

## Documentation

[Указатель документации](docs/README.md) содержит все руководства, справочники и отчёты.

- [Возможности и команды CLI](docs/reference/cli.md) · [Первый проект и повседневные операции](docs/guides/cli.md)
- [Полная схема `almond.lua`](docs/reference/almond-lua.md) · [Управляемые проекты](docs/guides/managed-project.md) · [Совместимость TOML](docs/reference/almond-toml.md)
- [Пакеты Xmake](docs/guides/conan-xmake.md) · [Потребление из Bazel](docs/guides/conan-bazel.md) · [Lock и editable-зависимости](docs/guides/conan-delivery.md)
- [Решения Rider и Visual Studio](docs/guides/solutions.md) · [Реестр зависимостей](docs/reference/dependencies.md)
- [Настройка рабочей копии](docs/development/setup.md) · [Результаты квалификации](docs/README.md#результаты-квалификации)

## Build from source

```powershell
cargo build --release --locked
cargo test --locked
.\target\release\almond.exe --version
```

Установить CLI из checkout можно командой `cargo install --locked --path .`. Для Conan и сценариев квалификации можно создать `.venv` через `python tools/setup_dev.py`. [Настройка рабочей копии](docs/development/setup.md) · [Нативная проверка Windows](docs/guides/windows-setup.md) · [Выпуск RC](docs/development/setup.md#публикация-релиза-cli)

## License Notice

Автор и правообладатель оригинального Almond Build — **Хитров Владислав Витальевич (Almond)**. Almond Build Noncommercial License 1.0 разрешает некоммерческое использование, копирование, изменение и распространение. Для коммерческого использования требуется предварительное письменное разрешение правообладателя. [LICENSE](LICENSE) · [Исходный проект](https://github.com/Almond-Team/almond-build)

При распространении сохраняйте `LICENSE`, `NOTICE`, авторство, ссылку на исходный проект и применимые уведомления о сторонних материалах. Для изменённой копии укажите факт изменений. Сторонние компоненты сохраняют условия своих лицензий, а CodeQL CLI использует отдельные условия GitHub. [NOTICE](NOTICE) · [Тексты сторонних лицензий](LICENSES) · [Руководство по лицензированию](docs/reference/licensing.md)
