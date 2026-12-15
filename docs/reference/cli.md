# Справочник команды almond

## Введение

Rust CLI подготавливает инструменты Windows, разрешает Conan-граф, запускает Xmake и Bazel, экспортирует проекты Rider и Visual Studio и проверяет артефакты. Справочник перечисляет публичные команды текущего CLI по их встроенной справке. Описание значений манифеста и пошаговые сценарии находятся в отдельных руководствах. [Справочник Lua](almond-lua.md) · [Руководство по CLI](../guides/cli.md)

## Синтаксис и общие параметры

`almond <группа> <команда> --help` показывает справку на любом уровне без манифеста. В приведённых формах `<VALUE>` означает значение, `[VALUE]` — необязательный аргумент, `...` — возможность указать несколько значений. Глобальные флаги можно указывать до или после группы. У операций с локальными флагами используйте справку конкретной подкоманды.

| Общий параметр | Значение |
| --- | --- |
| `-h`, `--help`, `help` | Справка текущей команды, группы или корня. |
| `-V`, `--version` | Версия CLI. |
| `--workspace <DIR>` | Каталог начала поиска манифеста. По умолчанию текущий каталог. Для init и adopt также база относительного назначения. |
| `--format <FORMAT>` | `human`, `json`, `ndjson`. Без флага CLI выбирает `human`, когда stdout подключён к терминалу. При перенаправлении сохраняется исходный JSON результата. |
| `--color <WHEN>` | `auto` по умолчанию, `always`, `never`. Применяется к human. |
| `--non-interactive` | Отключает взаимодействие с дочерними инструментами. |
| `--conan-path`, `--xmake-path`, `--bazel-path`, `--clang-cl-path` | Путь к исполняемому файлу. Для Bazel допускается Bazelisk или закреплённый Bazel. |
| `--vs-root`, `--conan-home` | Корень установки Visual Studio и каталог кеша Conan соответственно. |

Пути инструментов могут быть абсолютными или относительными от workspace. База остальных путей зависит от операции. Например, `ide generate --solution-dir` разрешается от workspace, а локальный `release describe --artifact` читает переданный файл. `--profile` использует имя профиля из Lua. `--backend` выбирает доступный сборщик. `--offline` отключает Conan remotes. Для локальной сборки по-прежнему нужны исходники и инструменты. [Приоритет настроек и выходы](almond-lua.md#инструменты-и-локальные-настройки)

Для `project generate`, `deps sync`, подготовки и сборки проекта, установки, компиляции, тестов, запуска и экспорта IDE по умолчанию действует `--build-missing`. Conan собирает только нужные пакеты без совместимого бинарника. Явный `--no-build-missing` требует готовых пакетов. Одиночный `--build-editable` выбирает сборку зарегистрированных editable и несовместим с обоими флагами. Проверки, просмотр кандидата lock, перечисление и Clean не получают автоматического разрешения на сборку. `project generate --check` проверяет состояние без записи.

Экспорт IDE готовит зависимости без компиляции целей проекта. `refresh`, `watch`, Build и Rebuild используют режим сохранённого запроса. Для `ide run` и `ide debug` явный флаг меняет его только на этот запуск. У старых запросов без явного выбора применяется новый режим по умолчанию.

### Форматы результатов и коды возврата

| Режим | Успех | Ошибка |
| --- | --- | --- |
| Без `--format`, stdout в терминале | Тот же вывод, что у `human` | Код диагностики и текст в stderr |
| Без `--format`, stdout в пайпе, файле или захвачен процессом | JSON результата в stdout, без оболочки событий | Диагностика в stderr |
| `human` | Читаемый статус и поля результата в stdout, сообщения о прогрессе в терминальном stderr | Код диагностики и текст в stderr |
| `json` | Один объект `operation_finished` в stdout | Один объект ошибки в stdout |
| `ndjson` | Отдельный JSON-объект на каждой строке stdout. Обычно начало и окончание операции, для watch также промежуточные события | Событие ошибки в stdout. Ошибка разбора может возникнуть до стартового события |

Явный `--format` имеет приоритет. Например, `almond project info | ConvertFrom-Json` сохраняет поля вроде `name` на верхнем уровне. С `--format json` это поле находится внутри `result`, включая запуск из терминала.

Машинное событие имеет `schema_version` (сейчас 1), `event`, `operation`, `task_id` (общий для связанных событий), `target`, `status`, `diagnostic_code`, `diagnostic`, `artifacts` и `result`. Отсутствующая цель и диагностика могут быть `null`. В `artifacts` помещаются найденные пути результата, в `result` — полезная нагрузка или сведения о сбое. ANSI в машинном потоке отсутствует. Вывод дочерних операций сохраняется отдельно, в том числе в путях из отчёта. Для запуска из CI задайте `--non-interactive` явно.

В `human` экспорт IDE показывает путь решения, сборщик, количество профилей и целей, число изменений, состояние кеша, идентификатор запроса и путь к базе при её наличии. Run и Debug показывают запуск и журналы процесса. Watch сообщает о принятых и отклонённых правках и при остановке выводит счётчики. Для полного результата используйте пайп или явный машинный режим.

При ошибке `human` указывает операцию, код диагностики, известные профиль, цель и этап. Для дочернего инструмента CLI ищет причину в обоих потоках и показывает ограниченную выдержку. При недоступном журнале исходный статус сохраняется. Например, `Missing binary: gtest/1.17.0` в строгом режиме для `debug-tests` можно устранить командой `almond deps sync --profile debug-tests --build-missing`. При `ALMOND-CONAN-LOCK-STALE` сначала проверьте `almond deps lock preview`. При ошибке исходника ориентируйтесь на имя файла, строку и код компилятора, например `main.cpp(1): error C2065`.

Примеры для пустого каталога

```powershell
almond env tools --format json
almond ide generate invalid-ide --format json
almond project info --format ndjson
```

Первая команда возвращает `operation_finished` со статусом `ok` и списком закреплённых инструментов. Для второй `diagnostic_code` равен `ALMOND-CLI-ARGUMENT`, код выхода 2. Третья возвращает `operation_started` и `operation_finished` со статусом `failed` и `ALMOND-OPERATION`. Код выхода 1. `--help` и `--version` завершаются кодом 0, в явном машинном формате их текст находится в `result.text`.

| Код | Смысл |
| --- | --- |
| 0 | Успех, справка или версия. |
| 1 | Ошибка операции или дочернего процесса. Исходный код дочерней программы доступен в диагностике `ALMOND-PROCESS-EXIT`. |
| 2 | Ошибка синтаксиса CLI. |
| 124 | Истёк срок ожидания процесса. |
| 130 | Отмена процесса. |

## Команды

- [Проект](#project) · [Среда](#env) · [Инструменты](#tool)
- [Зависимости](#deps) · [Сборка](#build) · [Компиляция](#compile) · [IDE](#ide)
- [Тесты](#test) · [Производительность](#perf-и-inspect) · [Инспекция](#inspect) · [Качество](#quality)
- [Пакеты](#package) · [Выпуск](#release)

### env

`tools` выводит закреплённые версии. `doctor` проверяет инструменты для выбранного профиля, `setup` подготавливает инструменты и кеши. Проверяйте поддержку используемого профиля в руководстве Windows. [Подготовка Windows](../guides/windows-setup.md)

#### `env`

Discover pinned build tools and validate the Windows SDK

```text
Usage: almond env [OPTIONS] <COMMAND>
```

#### `env tools`

Find installed tools without downloading or activating them

```text
Usage: almond env tools [OPTIONS]

Options:
      --profile <PROFILE>              Use the profile's platform and compiler settings
      --backend <BACKEND>              Select the build backend. The workspace supplies the default [possible values: xmake, bazel]
```

#### `env doctor`

Validate the selected compiler, SDK and installed tools

```text
Usage: almond env doctor [OPTIONS]

Options:
      --profile <PROFILE>              Use the profile's platform and compiler settings
      --backend <BACKEND>              Select the build backend. The workspace supplies the default [possible values: xmake, bazel]
```

#### `env setup`

Validate the toolchain and prepare pinned builder executables in the workspace

```text
Usage: almond env setup [OPTIONS]

Options:
      --profile <PROFILE>              Use the profile's platform and compiler settings
      --backend <BACKEND>              Select the build backend. The workspace supplies the default [possible values: xmake, bazel]
      --offline                        Use only already installed or cached executables
```

### project

`init` создаёт Lua по умолчанию, `adopt` регистрирует нативный проект. `info` показывает прочитанную модель, `resolve` применяет условия профиля, `explain-config` показывает происхождение настроек. `generate --check` проверяет владение и актуальность файлов. Для миграции сначала проверьте кандидат `preview`, затем примените его по идентификатору. [Управляемые проекты](../guides/managed-project.md) · [Нативная регистрация](../guides/cli-adopt.md)

#### `project`

Inspect project declarations

```text
Usage: almond project [OPTIONS] <COMMAND>
```

#### `project init`

Create a Lua workspace

```text
Usage: almond project init [OPTIONS] [PATH]

Arguments:
  [PATH]  Destination, relative to the workspace flag if present

Options:
      --name <NAME>
          Name of the registered workspace. Defaults to the destination directory name
      --backend <BACKEND>
          Native backend to use [possible values: xmake, bazel]
      --cppstd <CPPSTD>
          C++ language baseline
      --kind <KIND>
          Scaffold an application or a library [possible values: app, library]
      --offline
          Prepare locks from cached inputs and installed tools
      --scaffold-only
          Write project files and defer toolchain preparation until the first build
      --with <NAME>
          Enable an optional workspace integration. Repeat for multiple integrations [possible values: agents, graphify, openspec]
      --managed
          Create a project whose targets are declared in almond.lua
      --native
          Create a project with native Conan and builder definitions
      --also-backend <ALSO_BACKEND>
          Also enable another backend for a managed workspace [possible values: xmake, bazel]
```

#### `project adopt`

Register existing native Conan and Xmake definitions

```text
Usage: almond project adopt [OPTIONS] [PATH]

Arguments:
  [PATH]  Destination, relative to the workspace flag if present

Options:
      --name <NAME>
          Name of the registered workspace. Defaults to the destination directory name
      --backend <BACKEND>
          Native backend to use [possible values: xmake, bazel]
      --cppstd <CPPSTD>
          C++ language baseline
      --kind <KIND>
          Scaffold an application or a library [possible values: app, library]
      --offline
          Prepare locks from cached inputs and installed tools
      --scaffold-only
          Write project files and defer toolchain preparation until the first build
      --with <NAME>
          Enable an optional workspace integration. Repeat for multiple integrations [possible values: agents, graphify, openspec]
```

#### `project check-lua`

Parse Lua 5.4 source and optionally check formatting with StyLua

```text
Usage: almond project check-lua [OPTIONS] [FILES]...

Arguments:
  [FILES]...  Lua files to check, relative to the starting directory. Defaults to the workspace manifest

Options:
      --stylua <STYLUA>                Also run StyLua in check and verify mode using this executable
```

#### `project resolve`

Resolve target conditions for a declared profile and backend

```text
Usage: almond project resolve [OPTIONS]

Options:
      --profile <PROFILE>
      --backend <BACKEND>              [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option with NAME=VALUE
```

#### `project info`

Print project metadata

```text
Usage: almond project info [OPTIONS]
```

#### `project generate`

Prepare managed inputs for build profiles or check their current receipts

```text
Usage: almond project generate [OPTIONS]

Options:
      --check                          Check existing generated files without writing or starting a backend
      --profile <PROFILE>              Restrict preparation to one profile
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the generated configurations
      --offline                        Disable Conan remotes. Local builds still require sources and tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
```

#### `project add-ignore`

Add generated-output rules to the workspace's ignore files

```text
Usage: almond project add-ignore [OPTIONS]

Options:
      --check                          List missing rules without changing files
```

#### `project feature`

Inspect or enable optional project integrations

При `project init` и `project adopt` повторите `--with <NAME>` для каждой интеграции. Это работает и с `--scaffold-only`. Для уже зарегистрированного проекта есть та же настройка через `project feature enable <NAME>`.

| Имя | Действие |
| --- | --- |
| `agents` | Создаёт `AGENTS.md`, если файл отсутствует. |
| `graphify` | Создаёт или дополняет `.graphifyignore`. Индекс строит отдельно установленный Graphify. |
| `openspec` | Запускает `openspec init --tools codex` через установленный OpenSpec, если в проекте ещё нет его конфигурации. |

```powershell
almond project init demo --scaffold-only --with agents --with graphify
almond project adopt existing --scaffold-only --with openspec
```

```text
Usage: almond project feature [OPTIONS] <COMMAND>
```

#### `project feature status`

Show which optional integrations exist in the workspace

```text
Usage: almond project feature status [OPTIONS]
```

#### `project feature enable`

Add files for an optional integration

```text
Usage: almond project feature enable [OPTIONS] <NAME>

Arguments:
  <NAME>  [possible values: agents, graphify, openspec]

Options:
      --openspec <OPENSPEC>            Explicit executable or JavaScript entry point for OpenSpec init
```

#### `project explain-config`

Explain settings for the requested profile and where their values came from

```text
Usage: almond project explain-config [OPTIONS]

Options:
      --profile <PROFILE>
      --backend <BACKEND>              Explain this backend instead of the workspace default [possible values: xmake, bazel]
```

#### `project profile`

Inspect named profiles

```text
Usage: almond project profile [OPTIONS] <COMMAND>
```

#### `project profile list`

List declared profiles and the default selection

```text
Usage: almond project profile list [OPTIONS]
```

#### `project profile show`

Print the effective settings of a profile

```text
Usage: almond project profile show [OPTIONS] [NAME]

Arguments:
  [NAME]  Profile identifier. Defaults to the workspace default
```

#### `project profile add`

Print a Lua declaration for a new profile

```text
Usage: almond project profile add [OPTIONS] <NAME>

Arguments:
  <NAME>  Identifier of the new profile

Options:
      --compiler <COMPILER>            [default: msvc] [possible values: msvc, clang-cl]
      --cppstd <CPPSTD>
      --mode <MODE>                    [possible values: debug, release, release-debug-info]
      --runtime <RUNTIME>              [possible values: dynamic, static]
```

#### `project profile default`

Print the Lua declaration that selects the default profile

```text
Usage: almond project profile default [OPTIONS] <NAME>

Arguments:
  <NAME>
```

### deps

Разрешение использует выбранный профиль и Conan host/build. `graph --view tree|json|dot` меняет представление внутри результата, `why` показывает пути к пакету, цели или обнаруженной системной библиотеке. `lock preview` / `apply` проверяют изменения Conan lock, `bzlmod preview` / `apply` работают с `MODULE.bazel.lock`. `deps add`, `remove`, `update` строят кандидат правки. Применяется кандидат по идентификатору через `deps lock apply`. Если декларации или исходный lock изменились, откройте новый просмотр. Для Conan Editable и vendor учитывайте владение исходниками и ограничения режима. [Зависимости и lock](../guides/conan-delivery.md)

<a id="remotes-каталог-и-bzlmod"></a>

Для внешних источников используйте `deps remote list`, `add` и `login`. `deps catalog show` читает записи каталога. Изменения Bzlmod и lock Conan просматриваются раздельно.

#### `deps`

Inspect resolved dependencies or review changes to them

```text
Usage: almond deps [OPTIONS] <COMMAND>
```

#### `deps graph`

Resolve and display the selected dependency graph

```text
Usage: almond deps graph [OPTIONS]

Options:
      --profile <PROFILE>              Select the build profile used for Conan resolution
      --backend <BACKEND>              Resolve target metadata with this workspace backend [possible values: xmake, bazel]
      --offline                        Use the local Conan cache
      --build-missing                  Let Conan build missing packages
      --view <VIEW>                    Select the graph representation embedded in the result [default: tree] [possible values: tree, json, dot]
```

#### `deps list`

List direct Conan requirements resolved for a profile

```text
Usage: almond deps list [OPTIONS]

Options:
      --profile <PROFILE>
      --backend <BACKEND>              [possible values: xmake, bazel]
      --offline
      --remote <REMOTE>                Override the workspace's default Conan remote for this resolution
```

#### `deps check`

Check whether binaries for a locked Conan graph are available

```text
Usage: almond deps check [OPTIONS]

Options:
      --profile <PROFILE>
      --backend <BACKEND>              [possible values: xmake, bazel]
      --offline
      --remote <REMOTE>                Override the workspace's default Conan remote for this resolution
```

#### `deps catalog`

Show qualified libraries and tools from the packaged catalog

```text
Usage: almond deps catalog [OPTIONS] [COMMAND]

Options:
      --category <CATEGORY>            Restrict the catalog to this category
      --include-unverified             Include entries without qualification evidence
```

#### `deps catalog show`

Show evidence and reported versions for one entry

```text
Usage: almond deps catalog show [OPTIONS] <NAME>

Arguments:
  <NAME>  Name or alias of the dependency
```

#### `deps remote`

Manage remotes in the selected workspace's Conan home

```text
Usage: almond deps remote [OPTIONS] <COMMAND>
```

#### `deps remote list`

List remotes registered in the workspace

```text
Usage: almond deps remote list [OPTIONS]
```

#### `deps remote add`

Register the named Conan remote URL

```text
Usage: almond deps remote add [OPTIONS] <NAME> <URL>

Arguments:
  <NAME>
  <URL>
```

#### `deps remote login`

Authenticate with Conan's credential environment

```text
Usage: almond deps remote login [OPTIONS] <NAME>

Arguments:
  <NAME>
```

#### `deps options`

Inspect or review Conan package options

```text
Usage: almond deps options [OPTIONS] <COMMAND>
```

#### `deps options show`

Show workspace-wide Conan option assignments

```text
Usage: almond deps options show [OPTIONS]
```

#### `deps options set`

Preview changing a Conan option and resolving it against the lock

```text
Usage: almond deps options set [OPTIONS] <ASSIGNMENT>

Arguments:
  <ASSIGNMENT>  Assignment in the form library/*:shared=True

Options:
      --offline
```

#### `deps sync`

Prepare a backend and its dependency metadata from the active lock

```text
Usage: almond deps sync [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `deps why`

Explain how a package, Conan component or system library is reached

```text
Usage: almond deps why [OPTIONS] <QUERY>

Arguments:
  <QUERY>  Package name, reference, package::component, or system library

Options:
      --profile <PROFILE>              Select the build profile used for Conan resolution
      --backend <BACKEND>              Resolve target metadata with this workspace backend [possible values: xmake, bazel]
      --offline                        Use the local Conan cache
      --build-missing                  Let Conan build missing packages
      --view <VIEW>                    Select the graph representation embedded in the result [default: tree] [possible values: tree, json, dot]
```

#### `deps lock`

Preview or apply a reviewed Conan lock

```text
Usage: almond deps lock [OPTIONS] <COMMAND>
```

#### `deps lock create`

Create a lock for all declared profiles if no active lock exists

```text
Usage: almond deps lock create [OPTIONS]

Options:
      --offline
```

#### `deps lock check`

Check that the active lock covers all declared profiles

```text
Usage: almond deps lock check [OPTIONS]

Options:
      --offline
```

#### `deps lock preview`

Resolve a candidate across all profiles and show the lock changes

```text
Usage: almond deps lock preview [OPTIONS]

Options:
      --clean                          Remove lock entries that no profile uses
      --offline
```

#### `deps lock apply`

Apply a candidate if its reviewed inputs are still current

```text
Usage: almond deps lock apply [OPTIONS] <ID>

Arguments:
  <ID>
```

#### `deps bzlmod`

Check or review the Bazel module lock

```text
Usage: almond deps bzlmod [OPTIONS] <COMMAND>
```

#### `deps bzlmod check`

Validate the active module lock without updating it

```text
Usage: almond deps bzlmod check [OPTIONS]

Options:
      --offline
```

#### `deps bzlmod preview`

Resolve a candidate in a separate workspace

```text
Usage: almond deps bzlmod preview [OPTIONS]

Options:
      --offline
```

#### `deps bzlmod apply`

Replace the lock using a previously reviewed candidate

```text
Usage: almond deps bzlmod apply [OPTIONS] <ID>

Arguments:
  <ID>
```

#### `deps add`

Preview adding a Conan requirement

```text
Usage: almond deps add [OPTIONS] <REFERENCE>

Arguments:
  <REFERENCE>  Conan recipe reference, including its version or range

Options:
      --build
          Declare a build tool requirement instead of a host requirement
      --bind <TARGET=COMPONENT[:public|private]>
          Bind a component to a project target, optionally with public visibility
      --option <NAME=VALUE>
          Set an option on the package in the matching Conan profile
      --offline
```

#### `deps remove`

Preview removing a Conan requirement

```text
Usage: almond deps remove [OPTIONS] <PACKAGE>

Arguments:
  <PACKAGE>  Package name without a version

Options:
      --build
      --offline
```

#### `deps update`

Preview refreshing a locked package or all packages

```text
Usage: almond deps update [OPTIONS] [PACKAGE]

Arguments:
  [PACKAGE]  Package name without a version, or omit to refresh the entire lock

Options:
      --offline
```

#### `deps vendor`

Inspect or synchronize vendored Conan packages

```text
Usage: almond deps vendor [OPTIONS] <COMMAND>
```

#### `deps vendor list`

List pinned local Conan package sources

```text
Usage: almond deps vendor list [OPTIONS]
```

#### `deps vendor sync`

Export the pinned recipes to the configured Conan cache

```text
Usage: almond deps vendor sync [OPTIONS] [NAME]

Arguments:
  [NAME]
```

#### `deps vendor add`

Preview registering a local Conan recipe and adding its requirement

```text
Usage: almond deps vendor add [OPTIONS] <SOURCE>

Arguments:
  <SOURCE>

Options:
      --bind <TARGET=COMPONENT[:public|private]>
      --option <NAME=VALUE>
      --offline
```

#### `deps vendor update`

Preview refreshing a recipe revision, optionally from a different workspace path

```text
Usage: almond deps vendor update [OPTIONS] <NAME>

Arguments:
  <NAME>

Options:
      --from <SOURCE>
      --offline
```

#### `deps editable`

Inspect or control workspace Conan editables

```text
Usage: almond deps editable [OPTIONS] <COMMAND>
```

#### `deps editable status`

Show Git submodules and their active Conan registrations

```text
Usage: almond deps editable status [OPTIONS]

Options:
      --offline
```

#### `deps editable sync`

Check out the revisions recorded in the Git index

```text
Usage: almond deps editable sync [OPTIONS] [NAME]

Arguments:
  [NAME]

Options:
      --offline
```

#### `deps editable enable`

Check out the pinned submodules and register them with Conan

```text
Usage: almond deps editable enable [OPTIONS] [NAME]

Arguments:
  [NAME]

Options:
      --offline
```

#### `deps editable disable`

Remove this workspace's active Conan registrations

```text
Usage: almond deps editable disable [OPTIONS] [NAME]

Arguments:
  [NAME]

Options:
      --offline
```

#### `deps editable add`

Add a Git submodule and preview its Conan declaration and lock

```text
Usage: almond deps editable add [OPTIONS] --conan-ref <REFERENCE> <URL>

Arguments:
  <URL>

Options:
      --conan-ref <REFERENCE>
      --path <PATH>
      --bind <TARGET=COMPONENT[:public|private]>
      --option <NAME=VALUE>
      --offline
```

#### `deps editable update`

Preview a new pinned commit for a declared editable

```text
Usage: almond deps editable update [OPTIONS] --commit <COMMIT> <NAME>

Arguments:
  <NAME>

Options:
      --commit <COMMIT>
      --preview                        Preview for later application with deps lock apply
      --offline
```

### build

`almond build` без подкоманды выполняет обычную сборку. При подготовке managed CLI сверяет входы и обновляет файлы, которыми владеет. Ручная правка файла генератора может остановить обновление. При действующем lock повторная подготовка использует закреплённое разрешение. Аргументы после `--` передаются отдельными значениями, у `build run` получателем служит приложение. Именованный запуск применяет свой каталог, окружение и аргументы. Для компиляции по метке Bazel используйте полную метку в тех командах, где поддерживается её выбор.

#### `build`

Configure, build, run, or clean a workspace

```text
Usage: almond build [OPTIONS] [-- <ARG>...] [COMMAND]


Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `build configure`

Prepare locked dependencies and configure native build files

```text
Usage: almond build configure [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `build project`

Build a project or a single target

```text
Usage: almond build project [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `build rebuild`

Rebuild a project or a single target

```text
Usage: almond build rebuild [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `build targets`

List actual targets in the selected backend configuration

```text
Usage: almond build targets [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `build install`

Build and install the selected target

```text
Usage: almond build install [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `build clean`

Clean previously built targets

```text
Usage: almond build clean [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `build run`

Run an executable target

```text
Usage: almond build run [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

### compile

`database` экспортирует базу команд компиляции для выбранного профиля/backend. `trace` и `shaders` работают с явными входами, `cache` сообщает состояние кеша. Возможности отличаются по инструментам. [Инструменты компиляции](../guides/compiler-tools.md)

#### `compile`

Compile targets or export the configured compiler commands

```text
Usage: almond compile [OPTIONS] <COMMAND>
```

#### `compile project`

Prepare and compile a project or a target

```text
Usage: almond compile project [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `compile database`

Export the compilation database from the active backend

```text
Usage: almond compile database [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `compile trace`

Record compiler timing in an isolated build configuration

```text
Usage: almond compile trace [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `compile shaders`

Build a backend shader target or compile and validate workspace SPIR-V

```text
Usage: almond compile shaders [OPTIONS]

Options:
      --target <TARGET>                Build an exact shader target declared by the selected backend
      --profile <PROFILE>
      --backend <BACKEND>              [possible values: xmake, bazel]
      --offline
      --source <SOURCE>                Select entry-point files under shaders/. Without this flag, scan that directory
      --entry <ENTRY>                  [default: main]
      --stage <STAGE>
      --vulkan-sdk <VULKAN_SDK>
      --slangc <SLANGC>
      --dxc <DXC>
      --spirv-val <SPIRV_VAL>
```

#### `compile cache`

Inspect local sccache and ccache statistics

```text
Usage: almond compile cache [OPTIONS] <OPERATION>

Arguments:
  <OPERATION>  Operation to perform [possible values: status]
```

### ide

Visual Studio по умолчанию получает `.slnx`, Rider — `.sln`. `--targets` принимает точные имена Xmake или метки Bazel и включает их зависимости. `--target-query` выбирает совпадения по `name`, `kind`, `group`. Эти формы выбора альтернативны. `--database` создаёт базу компиляции для выбранного либо стандартного профиля. `refresh` повторяет ранее сохранённый запрос. `watch` использует тот же запрос, объединяет события, учитывает новые и удалённые файлы и сохраняет последний успешный экспорт при ошибке. [Состав решения и действия IDE](../guides/solutions.md)

#### `ide`

Generate IDE projects from the workspace model

```text
Usage: almond ide [OPTIONS] <COMMAND>
```

#### `ide generate`

Create a solution or update its Almond records, preserving IDE sections in .sln. Prepare dependencies without building project targets

```text
Usage: almond ide generate [OPTIONS] <IDE>

Arguments:
  <IDE>  [possible values: visual-studio, rider]

Options:
      --backend <BACKEND>
          Override the workspace backend with another enabled backend [possible values: xmake, bazel]
      --option <NAME=VALUE>
          Override a declared option for the exported configurations
      --profile <PROFILE>
          Export one profile. Defaults to all profiles with the workspace default for launch
      --solution-dir <SOLUTION_DIR>
          Override local and project solution directories, relative to the workspace
      --solution-format <SOLUTION_FORMAT>
          Select the format. Defaults to slnx for Visual Studio and sln for Rider [possible values: sln, slnx]
      --builtin-msbuild
          Add fallback C++ imports for Rider's bundled MSBuild. Default for new Rider exports
      --native-msbuild
          Let the IDE's MSBuild resolve C++ imports. Default for new Visual Studio exports
      --offline
          Disable Conan remotes. Local builds still require sources and tools
      --build-missing
          Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing
          Require ready Conan binaries, overriding the development default or saved policy
      --database <DATABASE>
          Also export the compilation database. Uses the selected or default profile
      --launch <LAUNCH>
          Save a named launch and its environment for Run and Debug
      --targets <TARGET>...
          Include these exact targets and their dependencies. Defaults to all targets
      --target-query <QUERY>
          Select targets by comma-separated name, kind, or group criteria (key=pattern)

Examples:
  almond ide generate visual-studio --targets editor assets
  almond ide generate rider --target-query "kind=executable,group=Tools/**"
```

#### `ide open`

Create or update Almond records, preserve IDE sections in .sln and open the solution. Prepare dependencies without building project targets

```text
Usage: almond ide open [OPTIONS] <IDE>

Arguments:
  <IDE>  [possible values: visual-studio, rider]

Options:
      --backend <BACKEND>
          Override the workspace backend with another enabled backend [possible values: xmake, bazel]
      --option <NAME=VALUE>
          Override a declared option for the exported configurations
      --profile <PROFILE>
          Export one profile. Defaults to all profiles with the workspace default for launch
      --solution-dir <SOLUTION_DIR>
          Override local and project solution directories, relative to the workspace
      --solution-format <SOLUTION_FORMAT>
          Select the format. Defaults to slnx for Visual Studio and sln for Rider [possible values: sln, slnx]
      --builtin-msbuild
          Add fallback C++ imports for Rider's bundled MSBuild. Default for new Rider exports
      --native-msbuild
          Let the IDE's MSBuild resolve C++ imports. Default for new Visual Studio exports
      --offline
          Disable Conan remotes. Local builds still require sources and tools
      --build-missing
          Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing
          Require ready Conan binaries, overriding the development default or saved policy
      --database <DATABASE>
          Also export the compilation database. Uses the selected or default profile
      --launch <LAUNCH>
          Save a named launch and its environment for Run and Debug
      --targets <TARGET>...
          Include these exact targets and their dependencies. Defaults to all targets
      --target-query <QUERY>
          Select targets by comma-separated name, kind, or group criteria (key=pattern)
      --executable <EXECUTABLE>
          Select the IDE executable explicitly, relative to the workspace or absolute

Examples:
  almond ide generate visual-studio --targets editor assets
  almond ide generate rider --target-query "kind=executable,group=Tools/**"
```

#### `ide run`

Build and run the saved launch with its arguments, directory and environment

```text
Usage: almond ide run [OPTIONS] --solution <SOLUTION>

Options:
      --solution <SOLUTION>            An exported .sln or .slnx using --launch, relative to the workspace or absolute
      --profile <PROFILE>              Use a profile present in the solution. Defaults to its saved or workspace default profile
      --offline                        Disable Conan remotes. Local builds still require sources and tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
```

#### `ide debug`

Build the saved launch with its environment and attach the native debugger before execution

```text
Usage: almond ide debug [OPTIONS] --solution <SOLUTION> <EDITOR>

Arguments:
  <EDITOR>  [possible values: visual-studio, rider]

Options:
      --solution <SOLUTION>            An exported .sln or .slnx using --launch, relative to the workspace or absolute
      --profile <PROFILE>              Use a profile present in the solution. Defaults to its saved or workspace default profile
      --offline                        Disable Conan remotes. Local builds still require sources and tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --executable <EXECUTABLE>        Select the IDE executable explicitly, relative to the workspace or absolute
```

#### `ide refresh`

Update Almond records of an existing .sln, preserving IDE sections. Reuse the saved dependency policy without building project targets. Use ide generate to create a solution

```text
Usage: almond ide refresh [OPTIONS]

Options:
      --request <REQUEST>              Select a saved request. Defaults to the most recently exported solution
      --builtin-msbuild                Add fallback C++ imports for Rider's bundled MSBuild. Default for new Rider exports
      --native-msbuild                 Let the IDE's MSBuild resolve C++ imports. Default for new Visual Studio exports

Example: almond ide refresh --request <id-from-export>
```

Флаги режима MSBuild взаимоисключающие. Обновление без флага использует режим сохранённого запроса. [Руководство по решениям](../guides/solutions.md)

#### `ide watch`

Watch inputs and update Almond records of an existing .sln, preserving IDE sections. Reuse saved dependency policy without building project targets. Create it with ide generate

```text
Usage: almond ide watch [OPTIONS]

Options:
      --request <REQUEST>              Select a saved request. Defaults to the most recently exported solution

Example: almond ide watch --request <id-from-export>
```

### test

Цели `kind "test"` становятся доступны после выбора профиля. Фильтр ограничивает набор запуска. Fuzz, санитайзеры и покрытие требуют подходящего toolchain и входов. [Инструментирование](../guides/instrumentation.md)

#### `test`

List and run tests for a build profile

```text
Usage: almond test [OPTIONS] <COMMAND>
```

#### `test list`

List matching tests in a profile

```text
Usage: almond test list [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
      --filter <FILTER>                Select targets by name or glob
```

#### `test run`

Build and run matching tests

```text
Usage: almond test run [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
      --filter <FILTER>                Select targets by name or glob
```

#### `test fuzz`

Build and run a declared fuzzing executable

```text
Usage: almond test fuzz [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `test sanitize`

Build and run tests in an isolated sanitizer configuration

```text
Usage: almond test sanitize [OPTIONS] --kind <KIND> [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --kind <KIND>                    [possible values: asan, ubsan, asan-ubsan]
      --instrument-package <NAME>      Apply the instrumentation to this Conan host package. Repeat to select more packages
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
      --filter <FILTER>                Select targets by name or glob
```

#### `test coverage`

Collect raw LLVM coverage or merge it into a report

```text
Usage: almond test coverage [OPTIONS] <COMMAND>
```

#### `test coverage build`

Build a binary with Clang source-coverage instrumentation

```text
Usage: almond test coverage build [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --instrument-package <NAME>      Apply the instrumentation to this Conan host package. Repeat to select more packages
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

#### `test coverage run`

Run an instrumented executable and record its raw LLVM profile

```text
Usage: almond test coverage run [OPTIONS] --binary <BINARY> [-- <ARG>...]

Arguments:
  [ARG]...  Arguments passed directly to the executable after --

Options:
      --binary <BINARY>                LLVM source-coverage binary, relative to the workspace or absolute
      --profile <PROFILE>              Record the identity of this declared project profile
      --output <OUTPUT>                New directory for raw profiles and the input manifest
```

#### `test coverage report`

Merge raw profiles and export LLVM coverage for the identified binary

```text
Usage: almond test coverage report [OPTIONS] --binary <BINARY> --profile <MANIFESTS>

Options:
      --binary <BINARY>                The exact binary used for collection
      --profile <MANIFESTS>            Raw-profile manifest from coverage run. May be repeated
      --output <OUTPUT>                New directory for the indexed profile and JSON report
      --include <INCLUDE>              Restrict coverage to these source files
      --exclude <EXCLUDE>              Exclude filenames matching these LLVM regular expressions
```

### perf и inspect

Для бенчмарков объявляйте `kind "benchmark"` либо используйте поддерживаемый нативный сценарий. Команды подготовки, сравнения и публикации отчёта имеют отдельные предусловия. [Бенчмарки](../guides/benchmarking.md) · [Профилирование](../guides/profiling.md)

#### `perf`

Run declared performance workloads

```text
Usage: almond perf [OPTIONS] <COMMAND>
```

#### `perf bench`

List or run benchmark targets

```text
Usage: almond perf bench [OPTIONS] <COMMAND>
```

#### `perf bench list`

List benchmark targets declared by the project

```text
Usage: almond perf bench list [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
      --filter <FILTER>                Select targets by name or glob
```

#### `perf bench run`

Build and run matching benchmark targets

```text
Usage: almond perf bench run [OPTIONS] [-- <ARG>...]

Arguments:
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
      --filter <FILTER>                Select targets by name or glob
```

#### `perf bench baseline`

Save a validated measurement series as an immutable named baseline

```text
Usage: almond perf bench baseline [OPTIONS] --series <SERIES> <NAME>

Arguments:
  <NAME>

Options:
      --series <SERIES>
      --history <HISTORY>              [default: build/benchmarks/history]
```

#### `perf bench report`

Write an offline HTML and JSON benchmark report

```text
Usage: almond perf bench report [OPTIONS] --series <SERIES> --output <OUTPUT>

Options:
      --series <SERIES>
      --baseline <BASELINE>
      --output <OUTPUT>
```

#### `perf bench prepare-report`

Report the renderer available for local bench reports

```text
Usage: almond perf bench prepare-report [OPTIONS]
```

#### `perf bench prepare`

Verify or download the pinned Bencher executable

```text
Usage: almond perf bench prepare [OPTIONS]

Options:
      --offline
```

#### `perf bench probe`

Write a synthetic Bencher request without contacting a server

```text
Usage: almond perf bench probe [OPTIONS] --host <HOST> --output <OUTPUT>

Options:
      --host <HOST>
      --output <OUTPUT>
```

#### `perf bench publish`

Submit an explicit Google Benchmark result to a configured Bencher server

```text
Usage: almond perf bench publish [OPTIONS] --host <HOST> --project <PROJECT> --branch <BRANCH> --testbed <TESTBED> --raw <RAW>

Options:
      --host <HOST>
      --project <PROJECT>
      --branch <BRANCH>
      --testbed <TESTBED>
      --raw <RAW>
```

#### `perf profile`

Record and analyze sampled Windows CPU profiles

```text
Usage: almond perf profile [OPTIONS] <COMMAND>
```

#### `perf profile capture`

Record a workload with Windows Performance Recorder

```text
Usage: almond perf profile capture [OPTIONS] [-- <ARGUMENTS>...]

Arguments:
  [ARGUMENTS]...  Workload arguments, or explicit WPR arguments when --binary is absent

Options:
      --binary <BINARY>
      --pdb <PDB>
      --output <OUTPUT>
      --wpr <WPR>
      --wpr-profile <WPR_PROFILE>      Built-in WPR profile or an absolute .wprp path followed by !ProfileName [default: CPU]
      --timeout <TIMEOUT>              [default: 600]
```

#### `perf profile report`

Read a recorded ETL and export the sampled CPU stacks and thread waits

```text
Usage: almond perf profile report [OPTIONS] --record <RECORD> --output <OUTPUT>

Options:
      --record <RECORD>
      --output <OUTPUT>
      --xperf <XPERF>
      --html
```

#### `perf optimize`

Build a project's declared LTO or PGO workflow

```text
Usage: almond perf optimize [OPTIONS] <MODE> [-- <ARG>...]

Arguments:
  <MODE>    [possible values: lto, pgo, spgo]
  [ARG]...  Backend arguments, or application arguments for run, after --

Options:
      --backend <BACKEND>              Select a backend enabled in the workspace [possible values: xmake, bazel]
      --option <NAME=VALUE>            Override a declared option for the selected configuration
      --profile <PROFILE>              Select a declared build profile
      --target <TARGET>                Select an exact target name
      --launch <LAUNCH>                Use a named launch from almond.lua with build run
      --offline                        Disable Conan remotes. Local builds still require sources and build tools
      --build-missing                  Build missing Conan binaries (development default). Checks, listing and Clean stay strict
      --no-build-missing               Require ready Conan binaries, overriding the development default or saved policy
      --build-editable                 Build registered editable Conan dependencies in dependency order
      --database <DATABASE>            Export the compilation database to this file when configuring
      --prefix <PREFIX>                Install into this prefix, relative to the workspace or absolute
```

### inspect

Бинарники, символы и IR требуют соответствующих локальных анализаторов. Для каждого вызова подготовьте путь к входному артефакту.

#### `inspect`

Inspect executable metadata, symbols or compiler IR

```text
Usage: almond inspect [OPTIONS] <COMMAND>
```

#### `inspect binary`

Inspect executable headers, sections and imports

```text
Usage: almond inspect binary [OPTIONS] <PATH>

Arguments:
  <PATH>
```

#### `inspect symbols`

Inspect PDB metadata or native symbols

```text
Usage: almond inspect symbols [OPTIONS] <PATH>

Arguments:
  <PATH>
```

#### `inspect ir`

Build the native IR inspection target

```text
Usage: almond inspect ir [OPTIONS]

Options:
      --target <TARGET>                [default: ir]
      --profile <PROFILE>
      --offline
```

### quality

Конфиги берутся из проекта, локальных настроек или явно переданных аргументов. При проверке отформатированности используйте режим, который проверяет изменение файлов, например `project check-lua --stylua <exe>` для Lua. [Настройки качества](almond-lua.md#инструменты-и-локальные-настройки)

#### `quality`

Run source formatters, linters and documentation tools

```text
Usage: almond quality [OPTIONS] <COMMAND>
```

#### `quality format`

Check C++ source formatting

```text
Usage: almond quality format [OPTIONS]

Options:
      --fix                            Apply the formatter's changes to the source files
```

#### `quality lint`

Check workspace-owned Lua, Python and Bazel definitions

```text
Usage: almond quality lint [OPTIONS]
```

#### `quality analyze`

Run clang-tidy against the configured compilation database

```text
Usage: almond quality analyze [OPTIONS]

Options:
      --tool <TOOL>                    Analyzer to use [default: clang-tidy]
      --database <DATABASE>            Existing compilation database or its directory
      --profile <PROFILE>              Profile to prepare when exporting the compilation database
      --target <TARGET>                Restrict the exported database to an exact target
      --offline                        Prepare the selected profile from the local Conan cache
```

#### `quality docs`

Generate API documentation using Doxygen

```text
Usage: almond quality docs [OPTIONS]

Options:
      --config <CONFIG>                Doxygen configuration, absolute or relative to the workspace
```

### package

Упаковка использует Conan и выбранный backend. В managed учитываются поля `package` и рабочий backend, в native — проектный рецепт. Потребитель проверяется независимо от дерева проекта, когда выбран соответствующий сценарий. [Поставка Conan](../guides/conan-delivery.md)

#### `package`

Create and test packages using the selected Conan graph

```text
Usage: almond package [OPTIONS] <COMMAND>
```

#### `package create`

Build and publish the selected configuration into the local Conan cache

```text
Usage: almond package create [OPTIONS]

Options:
      --profile <PROFILE>
      --backend <BACKEND>              [possible values: xmake, bazel]
      --offline
      --build-missing                  Allow Conan to build missing dependency binaries
```

#### `package verify`

Run a standalone Conan test_package recipe against the package just created

```text
Usage: almond package verify [OPTIONS] --consumer <CONSUMER>

Options:
      --profile <PROFILE>
      --backend <BACKEND>              [possible values: xmake, bazel]
      --offline
      --consumer <CONSUMER>
```

#### `package bundle`

Bundle the recorded Conan binaries, locks, profiles, DLLs and symbols

```text
Usage: almond package bundle [OPTIONS]

Options:
      --profile <PROFILE>
      --backend <BACKEND>              [possible values: xmake, bazel]
      --offline
```

#### `package sbom`

Write a CycloneDX SBOM from the package's recorded dependency graph

```text
Usage: almond package sbom [OPTIONS]

Options:
      --profile <PROFILE>
      --backend <BACKEND>              [possible values: xmake, bazel]
      --offline
```

#### `package replay`

Restore a verified bundle into an isolated Conan cache, then compare the resolved binaries

```text
Usage: almond package replay [OPTIONS] --consumer <CONSUMER>

Options:
      --profile <PROFILE>
      --backend <BACKEND>              [possible values: xmake, bazel]
      --offline
      --consumer <CONSUMER>            Conan consumer directory, relative to the workspace or absolute
```

#### `package cache`

Transfer artifacts between Conan caches

```text
Usage: almond package cache [OPTIONS] <COMMAND>
```

#### `package cache export`

Save a set of Conan references into an archive

```text
Usage: almond package cache export [OPTIONS] <ARCHIVE>

Arguments:
  <ARCHIVE>

Options:
      --reference <REFERENCE>          [default: *]
```

#### `package cache import`

Restore a previously exported archive into the workspace's Conan cache

```text
Usage: almond package cache import [OPTIONS] <ARCHIVE>

Arguments:
  <ARCHIVE>
```

### release

`requirements` выводит необходимую матрицу для указанной версии. `describe` связывает файл с версией CLI, хешем и исходным коммитом. `verify` проверяет квалификационные свидетельства. Публикация RC происходит по тегу GitHub Actions. [Выпуск из checkout](../development/setup.md#публикация-релиза-cli)

#### `release`

Inspect release provenance and required qualification evidence

```text
Usage: almond release [OPTIONS] <COMMAND>
```

#### `release requirements`

Print the checks required by a release tag

```text
Usage: almond release requirements [OPTIONS] <TAG>

Arguments:
  <TAG>
```

#### `release describe`

Hash a binary or release archive and bind it to a source commit

```text
Usage: almond release describe [OPTIONS] --artifact <ARTIFACT> --commit <COMMIT>

Options:
      --artifact <ARTIFACT>
      --commit <COMMIT>
```

#### `release verify`

Verify that all required evidence matches the release archive and commit

```text
Usage: almond release verify [OPTIONS] --tag <TAG> --artifact <ARTIFACT> --commit <COMMIT> --evidence <EVIDENCE>...

Options:
      --tag <TAG>
      --artifact <ARTIFACT>
      --commit <COMMIT>
      --evidence <EVIDENCE>...         Files containing a schema version 1 evidence document
```

### tool

`tools` — видимый алиас `tool`. У `tool run` аргументы инструмента после `--` остаются отдельными. `tools luals` устанавливает редакторские декларации, конфигурация сохраняет пользовательские поля. [LuaLS](almond-lua.md#проверка-и-luals)

#### `tool`

Run workspace tools

```text
Usage: almond tool [OPTIONS] <COMMAND>
```

#### `tool list`

List tool versions pinned for Windows

```text
Usage: almond tool list [OPTIONS]
```

#### `tool luals`

Install LuaLS settings and Almond DSL declarations in the workspace

```text
Usage: almond tool luals [OPTIONS]
```

#### `tool run`

Run an executable with the workspace as its working directory

```text
Usage: almond tool run [OPTIONS] <EXECUTABLE> [-- <ARG>...]

Arguments:
  <EXECUTABLE>  Executable name or path
  [ARG]...      Arguments passed directly to the executable, after --

Options:
      --profile <PROFILE>              Activate the toolchain for this profile before running the executable
      --timeout <TIMEOUT>              Time allowed for the process tree, in seconds [default: 900]
```

## Примеры

```powershell
almond ide generate visual-studio --targets editor assets
almond ide generate rider --target-query "kind=executable,group=Tools/**"
almond build run --profile release -- --verbose "arg with spaces"
almond tool run bazel -- info output_base
```

Цели в примерах должны быть объявлены в выбранном проекте. Выбор `--targets editor assets` используется в Xmake. С Bazel замените имена на метки вида `//tools:editor`. Кавычки передают значение с пробелами как один аргумент.

## Ограничения

Windows положительно квалифицирован для отдельных связок MSVC и clang-cl и версий SDK. Операции native используют метаданные конкретного backend. Квалификация MSBuild не подтверждает поведение открытого окна IDE. В Windows-сценариях используйте отдельные рабочие каталоги для несовместимых профилей и сверяйте выбранное окружение с фактическим результатом команды. [Матрица](../qualification/build-qualification.md)
