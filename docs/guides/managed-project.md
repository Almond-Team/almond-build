# Управляемый проект Almond Build

## Введение

В managed-режиме `almond.lua` задаёт модель целей, пакета, опций и зависимостей. Almond переводит её в Xmake, Bazel и Conan. Существующий проект с собственными правилами можно зарегистрировать как native. [Справочник Lua](../reference/almond-lua.md) · [Нативная регистрация](cli-adopt.md)

## Модель проекта

Сначала задайте настройки `workspace`, затем профили, цели, требования и запуски. Именованные профили определяют компилятор, режим и runtime. Условные цели и варианты выбираются по профилю, платформе, backend и опциям. Conan разрешает отдельные host и build графы. Первый передаёт потребителям библиотеки и заголовки, второй предоставляет инструменты сборки.

Храните манифест, lock-файлы, созданные файлы backend и `.almond/generated.json` в Git. Собственные правила подключайте из отдельных файлов. [Вызовы и поля](../reference/almond-lua.md#workspace-и-профили)

## Примеры

### Минимальный манифест

Запустите `almond project init hello --backend xmake --cppstd 20 --kind app --scaffold-only`. Оставьте созданный `src/main.cpp`, а `almond.lua` можно описать так.

```lua
workspace "hello"
    backend "xmake"
    cppstd(20)
    defaultprofile "debug"
    solutionitems { "almond.lua" }

profile "debug"
    mode "debug"

profile "release"
    mode "release"

project "hello"
    kind "executable"
    files { "src/main.cpp" }
```

`almond project info` читает декларацию. `almond project resolve --profile release` показывает эффективный вариант. Если меняете формат Lua, `almond project check-lua` отдельно проверяет синтаксис. [Поля проекта и профиля](../reference/almond-lua.md#workspace-и-профили)

### Генерация и диагностика

`almond build`, подготовка и экспорт IDE автоматически обновляют устаревшие управляемые файлы в поддерживаемых маршрутах. `almond project generate --check` проверяет состояние без записи. При ручной правке файла из перечня перенесите изменения в рукописное расширение, верните исходное содержимое управляемого файла из истории проекта и повторите подготовку.

### Нативная сборка

`almond build configure --backend xmake --profile debug` готовит Conan-профили и файлы сборщика. `almond build run --profile debug --target hello` запускает выбранную цель. Если запускаете Xmake или Bazel отдельно, передавайте те же metadata и активацию того же профиля. Пути есть в отчёте подготовки. [Метаданные Xmake](conan-xmake.md) · [Метаданные Bazel](conan-bazel.md)

### Упаковка и решения

`almond package create --profile debug` использует managed-конфигурацию упаковки `package { ... }`, когда она объявлена. Согласуйте основной таргет и список компонентов с потребителями. `almond ide generate visual-studio` экспортирует решение со всеми объявленными профилями. `--profile debug` ограничивает экспорт одним профилем. [Схема package](../reference/almond-lua.md#workspace-и-профили) · [Состав и действия IDE](solutions.md)

### Именованные конфигурации запуска

Добавьте блок после объявления цели. Рабочий каталог `input` должен существовать к моменту запуска. Опциональные `arguments` и `environment` задают отдельные аргументы и строковые переменные окружения.

```lua
launch "smoke"
    launch_target "hello"
    working_directory "input"
    arguments { "--input", "sample with spaces.txt" }
    environment { DEMO_MODE = "smoke" }
```

```powershell
New-Item -ItemType Directory -Force input | Out-Null
almond build run --profile debug --launch smoke
almond ide generate visual-studio --launch smoke
```

При отборе целей включите `hello` в решение. `--solution-dir` управляет каталогом этого экспорта. [Схема launch](../reference/almond-lua.md#решение-и-запуск) · [Действия IDE](solutions.md#именованный-запуск-с-окружением)

### Зависимости и закрепления

Требования Conan задаются через `hostrequire` и `buildrequire` либо отдельным `dependencyfile`. В native применяются правила рецепта. Сборка использует текущий lock. Для пакета, доступного в локальном кеше, проверьте предложение об изменении перед применением.

```powershell
$review = almond deps add demo-lib/1.0 --bind "hello=api:public" --offline | ConvertFrom-Json
$review
almond deps lock apply $review.id
almond deps lock check --offline
```

Синтаксис `--bind` задаёт цель, компонент и опциональную видимость. `deps remove` и `update` также строят кандидаты. Для Bazel доступны `deps bzlmod check`, `preview` и `apply` для `MODULE.bazel.lock`. [Схема требований](../reference/almond-lua.md#conan-и-системные-зависимости) · [Lock, vendor и editable](conan-delivery.md)

### Инициализация и переход

По умолчанию init и adopt создают Lua. Для поддерживаемого TOML можно явно указать `--manifest-format toml`. Для уже существующего TOML выполните переход в отдельном состоянии проекта, где изменения удобно проверить.

```powershell
almond project info
$review = almond project migrate preview | ConvertFrom-Json
$review
almond project migrate apply $review.id
almond project info
```

Сравните профили, запуски, владение и закрепления. Для возврата используйте `almond project migrate rollback $review.id`. CLI проверяет исходное состояние перед применением и возвратом. Нативный манифест при таком переходе сохраняет нативный режим. [Совместимость схем 1 и 2](../reference/almond-toml.md) · [История миграции](../development/rust-cli-migration.md)

### Рукописные расширения

Объявите `extension(id, settings)` в managed-манифесте. Храните исходные файлы расширения в Git. Манифест выбирает символ, цели, стадию и входы. Изменения входов отслеживает Almond. Правило backend создаёт результаты и передаёт их сборщику. [Схема расширений](../reference/almond-lua.md#вычисление-и-расширения)

#### Conan

Conan экспортирует модуль и входы с исходниками. На стадии `package` хук пишет в `res/almond/<id>`, на стадии `generate` — в `extensions/<id>` внутри каталога генераторов. Второй аргумент функции — контекст с путями и настройками. Пример для отдельной цели `math`.

```lua
extension("package-notes", {
    backend = "conan",
    path = "extensions/package_assets.py",
    symbol = "install_notes",
    stage = "package",
    targets = { "math" },
    inputs = { "extensions/notes.txt" },
    outputs = { "notes.txt" },
})
```

[Модуль примера Almond Math](../../examples/qualification/managed-almond-math/extensions/package_assets.py)

#### Xmake

Xmake подключает Lua-файл и добавляет правило к указанным целям. Правило получает `almond.extension.<id>.inputs`, `directory` и `outputs` через `target:values`. Компилируемые результаты C и C++ должны быть объявлены и созданы до компиляции.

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

[Правило Almond Math](../../examples/qualification/managed-almond-math/extensions/xmake_codegen.lua) · [Вход правила](../../examples/qualification/managed-almond-math/extensions/value.cpp.in)

#### Bazel

Bazel загружает макрос из `.bzl` и вызывает его в пакете целевой библиотеки. Макросу передаются данные о цели, входах, исходниках и ресурсах. Объявите зависимости генерирующего правила в `srcs` или `tools`. Пути из `sources` и `resources` включаются в компиляцию или runfiles по правилам Bazel. [Макрос примера](../../examples/qualification/managed-almond-math/extensions/bazel_codegen.bzl)

## Ограничения

Используйте независимые каталоги и Conan-профили для разных ABI, backend и конфигураций. Активная цель должна иметь доступные зависимости в своём профиле. Managed Bazel поддерживает только часть атрибутов Xmake. Ограничения PCH, Windows resources и расширений описаны для конкретного backend. [Поля целей](../reference/almond-lua.md#цели-и-поля) · [Матрица квалификации](../qualification/build-qualification.md)
