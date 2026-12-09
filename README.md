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

Для сценария на Windows x64 установите Python 3.11 или новее, Visual Studio с набором MSVC x64 и Windows SDK, а также LLVM с clang-cl. Скачайте wheel Almond Build из GitHub Releases. Следующие команды создают окружение Python для CLI и устанавливают wheel с Conan и остальными Python-зависимостями. [Подготовка Windows](docs/guides/windows-setup.md) · [GitHub Releases](https://github.com/Almond-Team/almond-build/releases)

```powershell
$cliEnv = Join-Path $env:LOCALAPPDATA 'Almond\cli'
python -m venv $cliEnv
& (Join-Path $cliEnv 'Scripts\Activate.ps1')
$wheel = Read-Host 'Путь к скачанному файлу .whl'
python -m pip install $wheel
almond --version
```

Справочники в рабочей копии соответствуют её исходникам. Состав команд в установленном wheel показывает `almond --help`. [Сборка wheel из этого checkout](#build-from-source)

### Setup

Из каталога, где будет создан проект, выполните в PowerShell.

```powershell
almond project init demo --backend xmake --cppstd 20 --kind app
Set-Location .\demo
almond project info
```

Инициализация создаёт исходник, `almond.toml` со `schema = 2`, настройки игнорирования, определения сборки и `conan.lock`. Ниже — сокращённая модель приложения. Сгенерированный манифест также включает тестовую цель `demo-smoke` и дополнительные профили.

```toml
schema = 2

[project]
backends = ["xmake"]

[package]
name = "demo"
version = "0.1.0"
main_target = "demo"

[profiles.debug]

[targets.demo]
kind = "executable"
sources = ["src/main.cpp"]
```

Добавьте `--also-backend bazel` к вызову `project init`, чтобы включить второй сборщик и Bzlmod lock. Флаг `--native` выбирает нативный шаблон. Существующий проект с собственными файлами сборки подключается через `project adopt`. После ручной правки управляемой модели выполните `almond project generate`. [Поля манифеста](docs/reference/almond-toml.md) · [Подключение существующего проекта](docs/guides/cli-adopt.md)

### Commands

Выполните из `demo` после инициализации.

```powershell
almond build run
almond test run
almond ide generate rider --solution-dir .
```

| Команда | Действие |
| --- | --- |
| `almond env doctor` | Проверяет выбранный тулчейн. `almond env setup` подготавливает требуемые инструменты. |
| `almond deps sync` | Подготавливает закреплённые Conan-зависимости и метаданные сборщика. |
| `almond build project` | Подготавливает зависимости и собирает активные цели. `almond build run` собирает и запускает приложение. |
| `almond test run` | Собирает и запускает тесты выбранного профиля. |
| `almond ide generate rider` | Экспортирует решение со всеми профилями. Для Visual Studio укажите `visual-studio`. Флаг `--solution-dir .` помещает `.sln` в корень проекта. |

`almond <группа> <команда> --help` показывает синтаксис выбранной команды. [Все команды и флаги](docs/reference/cli.md) · [Пошаговое руководство по CLI](docs/guides/cli.md)

Rust CLI и манифест `almond.lua` проходят отдельную квалификацию. Руководство описывает сборку из Cargo, совместимость с TOML и проверку обоих форматов solution. [Перенос CLI на Rust и Lua](docs/development/rust-cli-migration.md)

### Extensions

Настройки, общие для команды, задавайте в `almond.toml`. Машинные пути и локальные параметры исполнения можно переопределить в соседнем `almond.local.toml`. Здесь Xmake получит локальный лимит компиляции и отдельный корень выходов.

```toml
[xmake]
jobs = 4
output_root = "build/local-xmake"
```

Для собственных правил управляемый манифест поддерживает `[xmake.extensions.<имя>]` для Lua, `[bazel.extensions.<имя>]` для Starlark и `[conan.extensions.<имя>]` для Python-хуков. Например, следующее объявление привязывает Lua-правило из квалификационного примера к цели `math` и передаёт ей сгенерированный исходник.

```toml
[xmake.extensions.math-codegen]
path = "extensions/xmake_codegen.lua"
symbol = "almond.math_codegen"
targets = ["math"]
inputs = ["extensions/value.cpp.in"]
outputs = ["value.cpp"]
```

Файл правила и его входы хранятся в проекте. Стадия, параметры и допустимые выходы зависят от сборщика. `almond project generate --check` сверяет файлы, которыми управляет генератор. [Настройки инструментов и их приоритет](docs/reference/almond-toml.md#источники-настроек-инструментов) · [Расширения Xmake, Bazel и Conan](docs/guides/managed-project.md#рукописные-расширения)

## Examples

Примеры в `examples/qualification/` используют самостоятельные цели. Из корня checkout команда `almond qualify list` перечисляет сценарии, а `almond qualify show <сценарий>` показывает его входы и параметры.

| Пример | Что можно проверить | Сценарий |
| --- | --- | --- |
| [managed-almond-math](examples/qualification/managed-almond-math) | Манифест библиотеки, переключение профилей и сборщиков, Conan-компоненты и рукописные расширения. | `managed-manifest` |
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
- [Схемы и поля `almond.toml`](docs/reference/almond-toml.md) · [Управляемые проекты](docs/guides/managed-project.md)
- [Пакеты Xmake](docs/guides/conan-xmake.md) · [Потребление из Bazel](docs/guides/conan-bazel.md) · [Lock и editable-зависимости](docs/guides/conan-delivery.md)
- [Решения Rider и Visual Studio](docs/guides/solutions.md) · [Реестр зависимостей](docs/reference/dependencies.md)
- [Настройка рабочей копии](docs/development/setup.md) · [Результаты квалификации](docs/README.md#результаты-квалификации)

## Build from source

Из корня checkout выполните в PowerShell. Локальное окружение позволяет запускать CLI из редактируемых исходников. Команда `pip wheel` собирает отдельный wheel в `dist/`. Его версия берётся из `pyproject.toml`.

```powershell
python tools/setup_dev.py
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -B -m almond_build.cli --version
& $python -B -m unittest discover -s tests/unit -p 'test_*.py'
& $python -m pip wheel --no-deps --wheel-dir dist .
```

Установка собранного wheel в чистое окружение и квалификация MSVC описаны отдельно. В Linux для локального окружения используйте `python3` и `./.venv/bin/python`. [Рабочая копия и проверка wheel](docs/development/setup.md) · [Нативная проверка Windows](docs/guides/windows-setup.md) · [Воспроизведение сценариев Debian](docs/development/debian-qualification.md)

## License Notice

Автор и правообладатель оригинального Almond Build — **Хитров Владислав Витальевич (Almond)**. Almond Build Noncommercial License 1.0 разрешает некоммерческое использование, копирование, изменение и распространение. Для коммерческого использования требуется предварительное письменное разрешение правообладателя. [LICENSE](LICENSE) · [Исходный проект](https://github.com/Almond-Team/almond-build)

При распространении сохраняйте `LICENSE`, `NOTICE`, авторство, ссылку на исходный проект и применимые уведомления о сторонних материалах. Для изменённой копии укажите факт изменений. Сторонние компоненты сохраняют условия своих лицензий, а CodeQL CLI использует отдельные условия GitHub. [NOTICE](NOTICE) · [Тексты сторонних лицензий](LICENSES) · [Руководство по лицензированию](docs/reference/licensing.md)
