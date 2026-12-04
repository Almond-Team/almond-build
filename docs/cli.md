# Команда Almond Build

`almond` подготавливает проект C++, разрешает зависимости через Conan и запускает Xmake или Bazel с выбранным профилем.

## Установка

Установите wheel из GitHub Releases или соберите его из рабочей копии `almond-build` с `pyproject.toml`. [GitHub Releases](https://github.com/Almond-Team/almond-build/releases)

Понадобятся PowerShell и Python 3.11 или новее. Для сборки на Windows x64 установите Visual Studio или Build Tools с MSVC x64, Windows SDK и LLVM с `clang-cl`. Проверка окружения сверяет LLVM с manifest даже для профиля MSVC. Команда `almond env setup` подготавливает инструменты сборщика. Git понадобится для editable-зависимостей через submodules. [Закреплённые версии](../config/windows-tools.json) · [Подготовка Windows](windows-setup.md)

Откройте PowerShell в каталоге исходников `almond-build`. Создайте отдельное окружение CLI и установите в него пакет. `pip` также установит закреплённые версии Conan и TOML Kit.

```powershell
$cliEnv = Join-Path $env:LOCALAPPDATA 'Almond\cli'
python -m venv $cliEnv
$cliScripts = Join-Path $cliEnv 'Scripts'
& (Join-Path $cliScripts 'python.exe') -m pip install .
$env:Path = "$cliScripts;$env:Path"
almond --version
```

### Сборка и установка команды `almond` из wheel

Соберите wheel из корня рабочей копии с `pyproject.toml`.

```powershell
python -m pip wheel --no-deps --wheel-dir dist .
```

Для текущей версии команда создаёт `dist/almond_build-0.1.0-py3-none-any.whl`. Чтобы установить его на другой машине, передайте туда файл и укажите его путь в `pip install`. Пример ниже устанавливает wheel сразу из `dist/` в отдельное окружение PowerShell.

```powershell
$cliEnv = Join-Path $env:LOCALAPPDATA 'Almond\cli'
python -m venv $cliEnv
$cliScripts = Join-Path $cliEnv 'Scripts'
& (Join-Path $cliScripts 'python.exe') -m pip install .\dist\almond_build-0.1.0-py3-none-any.whl
$env:Path = "$cliScripts;$env:Path"
almond --version
```

`--no-deps` ограничивает содержимое `dist/` wheel-файлом Almond Build. При установке `pip` также загружает закреплённый Conan и его зависимости из настроенного Python-индекса или кеша.

Для обновления из более новой рабочей копии используйте `pip install --upgrade .` тем же Python. В новом окне PowerShell добавьте каталог `Scripts` окружения в `PATH` текущего сеанса или запускайте `almond.exe` по полному пути.

### Установка из GitHub Releases

Подставьте версию опубликованного релиза. `pip` загрузит wheel и установит его вместе с зависимостями в `venv`.

```powershell
$version = '0.1.0'
$wheel = "https://github.com/Almond-Team/almond-build/releases/download/v${version}/almond_build-${version}-py3-none-any.whl"
$cliEnv = Join-Path $env:LOCALAPPDATA 'Almond\cli'
python -m venv $cliEnv
$cliScripts = Join-Path $cliEnv 'Scripts'
& (Join-Path $cliScripts 'python.exe') -m pip install $wheel
$env:Path = "$cliScripts;$env:Path"
almond --version
```

### Публикация релиза

Создайте тег `v<версия>` на коммите с workflow и той же версией в `pyproject.toml`. Отправка тега запускает GitHub Actions. Workflow собирает wheel, проверяет установку и запуск `almond` в чистом `venv` на Windows x64, затем прикрепляет проверенный файл к GitHub Release. [Workflow выпуска CLI](../.github/workflows/release-cli.yml)

```powershell
git tag -a v0.1.0 -m 'Almond Build 0.1.0'
git push origin v0.1.0
```

## Первая сборка

Выполните команды из каталога, где хотите создать тестовый проект. `project init` по умолчанию создаёт `almond.toml` со `schema = 2` и генерирует из него файлы сборки. Добавьте `--also-backend bazel` для второго сборщика.

```powershell
almond project init demo --backend xmake --also-backend bazel --cppstd 20 --kind app
Set-Location .\demo
almond build run --backend xmake
almond test run --backend bazel
```

`build run` соберёт и запустит приложение. `test run` выполнит тест шаблона. При инициализации CLI создаёт lock-файлы. Если включён Bazel, CLI также подготавливает Bazel и разрешает модули Bzlmod. При сборке управляемого проекта CLI находит инструмент в локальном кеше или загружает закреплённую версию. Для предварительной подготовки инструментов используйте `almond env setup --backend <сборщик>`.

Для отдельного проекта Bazel выполните следующий пример из родительского каталога.

```powershell
almond project init demo-bazel --backend bazel --cppstd 23 --kind app
Set-Location .\demo-bazel
almond build run
almond test run
```

Выберите C++20 или C++23 для любого сборщика. Для библиотеки передайте `--kind library` и используйте `almond build`. Команда `almond project info` показывает проект и пути к его lock-файлам. Из родительского каталога можно вызвать `almond --workspace .\demo build`. [Настройка управляемого проекта](managed-project.md)

Скрипты, которым нужен прежний шаблон с редактируемыми `conanfile.py` и `xmake.lua`, должны передавать `--native`. `--managed` остаётся явным выбором генерации. Повторный `project init` без этих флагов продолжает подготовку в режиме, записанном в существующем манифесте.

```powershell
almond project init demo-native --native --backend xmake --cppstd 20 --kind library
almond --workspace .\demo-native build
```

`almond env doctor` показывает обнаруженные компиляторы и SDK, а `almond env tools` — доступные сборочные инструменты. Передайте `--offline` для повторного запуска с заполненным локальным кешем. Для проекта Bazel заранее подготовьте кеш сборщика и кеш репозиториев для выбранного реестра.

## Профили проекта

`almond.toml` хранит стандарт, сборщик и именованные конфигурации. CLI ищет его вверх от текущего каталога или от каталога `almond --workspace <путь>`.

```powershell
almond project info
almond project profile list
almond project profile add clang-release --compiler clang-cl --cppstd 23 --mode release
almond project profile show clang-release --prepare
almond project profile default clang-release
```

Явно выбранный профиль имеет приоритет над `default_profile` проекта. Базовые профили называются `debug`, `release-debug-info` и `release`. В каждом можно задать компилятор, стандарт, режим и CRT. Host-профиль описывает целевой код, отдельный build-профиль описывает инструменты машины сборки. Пути к обоим профилям и фактическую конфигурацию показывает `project profile show --prepare`.

В `schema = 2` стандартные профили получают `mode` из точного имени, если поле отсутствует. Явное значение имеет приоритет. Для произвольного имени укажите `--mode` при добавлении профиля. В `schema = 1` и нативном манифесте отсутствующий `mode` означает `debug` для любого имени. [Примеры профилей и переход между схемами](managed-project.md#инициализация-и-переход)

## Подключение существующего проекта

Сначала подключите генераторы Almond Build в Conan-рецепте и их метаданные в файлах сборщика. Затем зарегистрируйте проект командой `project adopt`. В руководстве ниже приведены проверенные примеры `conanfile.py`, `xmake.lua`, `BUILD.bazel` и `MODULE.bazel` с одной зависимостью Eigen. [Пошаговое подключение Xmake и Bazel](cli-adopt.md)

Шаблон читает прямые требования из `almond-requires.json`. Для существующего рецепта, который уже читает такой файл, `project adopt --manage-requirements` разрешает CLI менять декларации. Собственный рецепт и его цели продолжают работать через `project adopt` со штатным управлением требованиями в проекте.

Опции `--with agents`, `--with graphify` и `--with openspec` подключают дополнительные интеграции. Их также можно включить через `project feature enable <feature>`. Для OpenSpec используется его установленная команда. `project add-ignore --check` показывает план изменений. Команда `project add-ignore` добавляет правила перед пользовательскими, поэтому исключения в их существующем порядке сохраняются. Содержимое `vendor/` доступно Git и исключается из индекса при включённом Graphify.

## Зависимости

```powershell
almond deps catalog --category blas-lapack
almond deps catalog show mkl
almond deps add eigen/5.0.1 --target demo --component eigen3
almond build --build-missing
almond deps graph
```

В управляемом проекте `deps add` записывает требование в `almond.toml` и добавляет совместимое разрешение в `conan.lock`. Для объявления связи с целью используйте `--target demo --component eigen3`. В проектах, созданных с `--native`, команда работает с `almond-requires.json`. Если меняются уже закреплённые записи, CLI показывает кандидат для подтверждения. `--build-missing` позволяет собрать отсутствующие бинарники в выбранном профиле. [Привязки компонентов управляемого проекта](managed-project.md#зависимости-и-закрепления)

Для обновления сначала просмотрите изменения версий, ревизий и доступности бинарников. После просмотра примените нужный кандидат по его `id`.

```powershell
$candidate = almond deps update eigen --preview | ConvertFrom-Json
$candidate.profiles | ConvertTo-Json -Depth 20
almond deps lock apply $candidate.id
```

Храните `conan.lock` и, для Bazel, `MODULE.bazel.lock` вместе с исходниками. На другой машине `almond build` использует эти закрепления, а `almond deps sync` отдельно подготавливает метаданные профиля. Операции проверки и обновления Bzlmod выполняются через `almond deps bzlmod`.

`deps graph` показывает разрешённые пакеты и связи host/build. `deps check` проверяет наличие бинарников. `deps remote add` и `deps remote login` работают с локальным Conan-кешем проекта. Для локальной исходной библиотеки используйте `deps vendor add vendor/my-library`. Укажите `--import` для копирования внешнего локального дерева под `vendor/`. Корень библиотеки должен содержать `conanfile.py`, который экспортирует её источники и публичные компоненты. Компилируемому пакету нужен `xmake.lua`, header-only пакету достаточно рецепта и экспортируемых заголовков. `deps vendor sync` проверяет закреплённую ревизию, а `deps vendor update` готовит кандидат для подтверждения.

`deps editable add <git-url> --conan-ref name/version` добавляет Git submodule в checkout. `deps editable enable` и `disable` переключают источник в локальном кеше. `deps editable update <name> --commit <sha> --preview` показывает Git-коммит и изменения Conan. Кандидат применяется через `deps lock apply <id>`.

## Сборка и решения

`almond build` подготавливает закреплённые зависимости и собирает проект. `almond compile project` запускает штатную компиляцию и линковку уже подготовленного проекта. `almond compile database` сохраняет базу команд компиляции. `almond compile trace` записывает MSVC Build Insights или Clang time trace. `almond compile cache status` показывает статистику доступного кеша компиляции.

`almond compile shaders --source compute.slang` компилирует точку входа из `shaders/` и проверяет SPIR-V. Путь задаётся относительно `shaders/`. Повторите `--source` для нескольких точек входа или передайте `--target` для собственной цели сборщика.

Выбранный профиль умеют использовать `build run`, `build clean`, `build install` и `test run`.

`almond ide generate rider` и `almond ide generate visual-studio` генерируют решения под `build/rider/`. Действия Build, Clean и Rebuild вызывают профильный скрипт через тот же Python. Сгенерированным действиям нужна подготовленная рабочая копия и локальный Conan-кеш. Если изменился профиль, повторите генерацию. Для Bazel отдельно доступны `deps bzlmod check`, `update` и `apply`.

```powershell
almond build run --profile release
almond ide open visual-studio --profile debug
```

Для Rider укажите `almond ide open rider`. Если `rider64.exe` отсутствует в `PATH`, передайте путь к нему через `--executable` или откройте файл `.sln`, путь к которому выводит `ide generate`. В управляемом проекте `--backend` и `--profile` выбирают решение, а `--working-dir` и повторяемый `--run-arg` задают рабочий каталог и аргументы Run и Debug. Скрипты решения используют сохранённые пути инструментов. Для прежних Xmake-проектов добавьте `xmake.exe` в окружение IDE.

Чтобы использовать одни параметры запуска в терминале и IDE, добавьте в `almond.toml` проекта `demo` следующий раздел. Значение `target` берётся из имени таблицы `[targets.<имя>]`.

```toml
[launch.smoke]
target = "demo"
working_dir = "."
args = ["--input", "sample with spaces.txt"]
```

```powershell
almond project generate
almond build run --launch smoke
almond ide generate visual-studio --launch smoke
almond ide open rider --launch smoke --solution-dir .
```

`--launch` требует управляемый манифест `schema = 2`. Для разового запуска используйте `--target` и аргументы после `--`, а для IDE также доступны `--working-dir` и `--run-arg`. Именованный запуск и эти разовые параметры используются в отдельных вызовах. [Поля конфигурации запуска](managed-project.md#именованные-конфигурации-запуска)

`--solution-dir .` помещает `.sln` в корень, даже если CLI запущен через `--workspace` из родительского каталога. Для постоянного размещения добавьте `[ide]` с `solution_dir = "."` в управляемый манифест. Флаг переопределяет манифест. По умолчанию `.sln`, служебные проекты и скрипты находятся под `build/rider/`. При экспорте `.sln` в другое место связанные проекты остаются под `build/rider/`. [Решения Rider и Visual Studio](solutions.md)

Проверенные конфигурации и результаты нативных запусков описаны в отчёте. [Квалификация Almond CLI](cli-qualification.md)

## Квалификация, измерения и поставка

В checkout Almond Build `almond qualify list` показывает доступные сценарии, а `almond qualify show <сценарий>` — входы нативного сценария. В `almond qualify run <сценарий> -- <аргументы>` можно указать собственный каталог `--work` или `--output`. `almond qualify report` показывает результаты запусков и пути к журналам. Успешная проверка наличия SDK сама по себе подтверждает только обнаружение. Для выполнения вычислений ориентируйтесь на отчёт конкретного сценария и проверенную конфигурацию устройства.

`almond perf bench run`, `baseline` и `report` работают с локальными результатами. `bench probe` сохраняет `request.json` с аргументами Bencher и контрольный Google Benchmark JSON. Отправка начинается только по команде `bench publish` с указанным сервером.

`almond package create` собирает пакет по закреплениям выбранного профиля. Для управляемого проекта сборщик упаковки берётся из `package.backend` в `almond.toml`. `package verify --consumer <путь>` проверяет пакет независимым Conan test package. `package bundle` сохраняет архив кеша, runtime-файлы, символы, lock-файлы, SBOM и манифест. `package replay --consumer <путь>` поднимает отдельный кеш и сверяет закреплённые идентификаторы пакетов.

## Матрица команд

Перед группой команд можно указать `--workspace <путь>`. Сборочные команды используют профиль проекта. `--profile <имя>` выбирает профиль, `--backend <сборщик>` выбирает один из включённых сборщиков управляемого проекта, а `--offline` использует подготовленный кеш. `--help` показывает параметры выбранной команды.

| Группа | Команды после `almond` |
| --- | --- |
| `env` | `doctor`, `tools`, `setup` |
| `project` | `init [путь] [--native\|--managed] --cppstd {20,23} --backend {xmake,bazel} [--also-backend <сборщик>] --kind {app,library}`, `adopt [путь]`, `adopt --managed --manifest <файл> [--apply <id>]`, `adopt --managed --rollback <id>`, `generate [--check\|--restore-generated]`, `info`, `add-ignore [--check]`, `feature status`, `feature enable <graphify\|openspec\|agents>` |
| `project profile` | `list`, `show <имя> [--prepare]`, `add <имя>`, `default <имя>` |
| `deps` | `list`, `graph`, `check`, `sync [--build-missing]`, `add <reference>`, `remove <имя>`, `options show`, `options set <имя>=<значение>`, `update [имя] [--to <reference>] [--preview]` |
| `deps catalog` | `catalog [--category <категория>] [--include-unverified]`, `catalog show <имя>` |
| `deps lock` | `create`, `check`, `apply <id>` |
| `deps bzlmod` | `check`, `update`, `apply <id>` |
| `deps remote` | `list`, `add <имя> <url>`, `login <имя>` |
| `deps vendor` | `list`, `add <путь> [--import]`, `sync [имя]`, `update <имя> [--from <путь>] [--preview]` |
| `deps editable` | `add <url> --conan-ref <reference> [--path <путь>]`, `status`, `sync [имя]`, `enable [имя]`, `disable [имя]`, `update <имя> --commit <sha> [--preview]` |
| `build` | `build` или `build project`, `configure`, `targets`, `run --launch <имя>` или `run [--target <цель>] -- <аргументы>`, `install [--prefix <путь>]`, `clean` |
| `compile` | `project`, `database [--target <цель>]`, `trace [--target <цель>]`, `shaders [--source <файл>] [--target <цель>]`, `cache status` |
| `ide` | `generate <rider\|visual-studio>` и `open <rider\|visual-studio>` с `[--launch <имя>] [--solution-dir <каталог>]` |
| `test` | `list`, `run [--filter <выражение>]`, `sanitize --kind <режим>`, `fuzz --target <цель> -- <аргументы>`, `coverage run [--binary <EXE>]`, `coverage report -- <аргументы>` |
| `quality` | `format [--fix]`, `lint`, `analyze [--database <путь>]`, `docs [--config <файл>]` |
| `perf bench` | `run`, `baseline <имя>`, `report`, `prepare-report`, `prepare`, `probe`, `publish`. Для вызова с параметрами можно использовать `--`, например `bench probe -- --host <url> --output <путь>`. |
| `perf profile` | `capture --binary <EXE> [--pdb <PDB>] -- <аргументы>`, `report -- <аргументы>` |
| `perf optimize` | `optimize <lto\|pgo\|spgo> [--target <цель>]` |
| `inspect` | `binary <путь>`, `symbols <путь>`, `ir --target <цель>` |
| `package` | `create`, `verify --consumer <путь>`, `bundle`, `sbom`, `replay --consumer <путь>`, `cache export <архив>`, `cache import <архив>` |
| `qualify` | `list`, `show <сценарий>`, `run <сценарий> -- <аргументы>`, `report` |
| `tool` | `list`, `run <имя> -- <аргументы>` |

Для `test sanitize` выбирайте профиль с доступным runtime выбранного санитайзера. `test fuzz` запускает объявленную сборщиком цель. `test coverage run` использует clang-cl. С `--binary` команда записывает входной манифест для уже собранного инструментированного EXE. Этот манифест, `selection.json` из профиля покрытия и тот же EXE передаются в `test coverage report`. Для `perf optimize` и `inspect ir` используйте цели, в которых проект объявляет нужные флаги и артефакты.
