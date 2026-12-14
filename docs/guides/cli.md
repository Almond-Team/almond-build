# Команда Almond Build

## Введение

`almond` читает `almond.lua`, подготавливает инструменты и Conan-зависимости, собирает проект и экспортирует решения. Для каждой команды доступна справка через `--help`. [Все команды и флаги](../reference/cli.md)

## Установка

Распакуйте `almond-windows-x64.zip` из GitHub Releases, установите Microsoft Visual C++ Redistributable x64 и добавьте расположение `almond.exe` в `PATH`. Сборка из checkout выполняется через `cargo build --release --locked`. Установите Conan отдельно, затем проверьте окружение через `almond env doctor`. [GitHub Releases](https://github.com/Almond-Team/almond-build/releases) · [Настройка рабочей копии](../development/setup.md) · [Подготовка Windows](windows-setup.md)

## Результат и диагностика

В терминале CLI показывает краткий итог. Для такого же вывода при перенаправлении укажите `--format human --color never`. Команды Rider и MSBuild явно выбирают `human`. При ошибке смотрите stderr. Для автоматизации без флага в пайпе доступен сам результат. С `--format json` он вложен в поле `result`, а `--format ndjson` выдаёт отдельные события с общим идентификатором задачи.

```powershell
$export = almond ide generate rider | ConvertFrom-Json
almond ide refresh --request $export.request --format human --color never
almond ide watch --request $export.request --format ndjson
```

При первом запуске Conan может собрать недостающие пакеты. Чтобы требовать готовые бинарники, укажите `--no-build-missing` при экспорте. [Форматы результатов и коды возврата](../reference/cli.md#форматы-результатов-и-коды-возврата)

## Примеры

### Первая сборка

Из родительского каталога выполните команды в PowerShell. `--scaffold-only` отделяет запись файлов от подготовки инструментов и lock.

```powershell
almond project init demo --backend xmake --cppstd 20 --kind app --scaffold-only
Set-Location .\demo
almond project check-lua
almond project info
almond build run --profile release
```

Проект получает `almond.lua`, исходники и файлы сборки. Чтобы запускать тесты через `almond test run`, объявите цель `kind "test"`. Задайте `--backend bazel` для основного Bazel, `--also-backend bazel` для второго backend, `--native` для шаблона с вручную редактируемыми целями. `almond env tools` показывает закреплённые версии, а `almond env doctor` проверяет инструменты. Для повторного запуска используйте `--offline`, когда кеш заполнен. [Настройка управляемого проекта](managed-project.md)

При `project init` и `project adopt` можно добавить `--with agents --with graphify` для включения обеих интеграций. Также доступно `--with openspec`, если OpenSpec установлен. [Все интеграции](../reference/cli.md#project-feature)

### Профили проекта

Профили в `almond.lua` объявляются через `profile`. Для своего имени задайте `mode` явно. Используйте `compiler "clang-cl"` для LLVM с ABI MSVC. `runtime` выбирает CRT, а `cppstd(23)` переопределяет общую версию языка. `defaultprofile` задаёт профиль для команд, когда `--profile` опущен.

```powershell
almond project profile list
almond project profile show debug
almond project explain-config --profile debug
```

В каждом профиле Conan получает отдельные настройки host и build. Читайте значения и источники в отчёте. [Профили и настройки](../reference/almond-lua.md#workspace-и-профили)

### Подключение существующего проекта

Подготовьте `conanfile.py` и файлы Xmake или Bazel, затем выполните `almond project adopt --backend xmake --cppstd 20 --kind app`. По умолчанию регистрация записывает Lua и сохраняет определения целей в выбранном backend. Для отдельной проверки без подготовки используйте `--scaffold-only`. [Рецепты и инструкции](cli-adopt.md)

### Зависимости

`almond deps sync --profile debug` подготавливает метаданные с действующим lock. `deps graph --view dot` возвращает граф, `deps why <имя>` объясняет, почему пакет или системная библиотека участвует в конфигурации. `deps add`, `remove` и `update` дают кандидат. Изучите вывод и примените кандидат через `deps lock apply <id>`. Чтение host и build, vendor/editable и отдельная проверка Bzlmod описаны отдельно. [Управляемые требования](managed-project.md#зависимости-и-закрепления) · [Поставка Conan](conan-delivery.md)

### Сборка и решения

В scaffolded-проекте из первого примера экспортируйте solution и базу компиляции.

```powershell
almond build run --profile release
almond ide generate visual-studio --solution-format slnx --database build/compile_commands.json
almond ide generate rider --solution-format sln --solution-dir .
almond ide refresh
```

`ide open` дополнительно открывает редактор. Для точных имён используйте `--targets`, для выборки по атрибутам — `--target-query`. После изменения файлов `ide refresh` повторяет последний запрос, а `ide watch` делает это во время работы. Для параметров Run и Debug задайте `launch` в Lua. Для разовой передачи аргументов приложению используйте `build run -- <аргументы>`. [Состав и действия IDE](solutions.md) · [Именованные запуски](managed-project.md#именованные-конфигурации-запуска)

### Квалификация, измерения и поставка

Для проекта `almond test run` и `almond perf bench run` запускают объявленные цели. `almond package create` создаёт пакет по выбранному графу, `package verify` проверяет его потребление. `almond release requirements`, `describe` и `verify` описывают артефакт и свидетельства готовности. [Поставка Rust CLI](../development/setup.md#публикация-релиза-cli)

## Ограничения

Для Xmake и Bazel применяются конфигурации, квалифицированные для конкретных toolchain. Для работы без сети должны быть подготовлены локальные инструменты и кеши пакетов. Точные возможности и результаты см. в матрице. [Результаты квалификации](../README.md#результаты-квалификации)

## Справочник команд

[Все команды и форматы](../reference/cli.md) · [Все поля `almond.lua`](../reference/almond-lua.md)
