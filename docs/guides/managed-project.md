# Управляемый проект Almond Build

## Введение

Манифест управляемого проекта задаёт общие объявления пакета, опций, целей и зависимостей. Назначение режима и общих полей отличается от регистрации существующего проекта через `almond project adopt`. [Поля `almond.toml` и настройки инструментов](../reference/almond-toml.md)

## Модель проекта

| Раздел | Содержание |
| --- | --- |
| `schema`, `project` | Версия формата, включённые сборщики, сборщик, стандарт и профиль по умолчанию. |
| `package` | Имя и версия Conan-пакета, сборщик упаковки, основная цель и список целей `components` для экспорта. |
| `options`, `profiles` | Булевы значения или таблицы с `values` и `default`. Профиль задаёт `compiler`, `cppstd`, `mode`, `runtime`, `platform`, `arch` и переопределения `options`. Доступность платформы и профиля при сборке зависит от подключённого toolchain. |
| `targets` | Идентификаторы целей, нативные имена и для Bazel путь `bazel_package`. Возможны `header-only`, `static`, `shared`, `library`, `executable` и `test`. Для `library` булева опция `shared_if` выбирает вид артефакта. |
| `targets.*.when`, `targets.*.variants` | Условия `options`, `platforms`, `profiles` и `backends`. `when` включает цель, `variants` добавляет к ней исходники, исключения, ресурсы, include-пути, определения, флаги, системные библиотеки или связи `deps` и `public_deps`. |
| `dependencies` | `host` и `build` задают Conan references. Записи `host` связывают компоненты с целями через `bindings`. Оба сборщика используют один граф для каждого контекста Conan. `options` задаёт scoped Conan-опции зависимостей. |
| `extensions`, `xmake.extensions`, `bazel.extensions`, `conan.extensions`, `bazel.modules` | Рукописные файлы подключаются по относительному пути, символу, стадии и области действия. Вложенная таблица выбирает сборщик по своему имени. `bazel.modules` описывает инфраструктурные Bzlmod-модули отдельно от Conan-пакетов. |
| `launch`, `ide` | Именованные запуски и каталог для `.sln` в манифесте `schema = 2`. |

Пути задаются относительно корня проекта через `/`. Правила и исходники остаются файлами проекта. Манифест владеет переносимой моделью, а сгенерированные точки входа считаются её результатом.

Ошибка в поле манифеста указывает путь к декларации. При отключённой зависимости или цикле сообщение также показывает сборщик и профиль. В самостоятельном [примере Almond Math](../../examples/qualification/managed-almond-math/almond.toml) есть условная цель FFI, варианты `shared` и компонентные привязки одного Conan-пакета.

## Примеры

### Минимальный манифест

Этот пример определяет программу из `src/main.cpp`. Профиль `debug` используется по умолчанию, а `release` выбирает C++23. Проект разрешает оба сборщика и явно назначает Xmake для сборки при упаковке.

```toml
schema = 2

[project]
backends = ["xmake", "bazel"]
backend = "xmake"
cppstd = 20
default_profile = "debug"

[package]
name = "hello"
version = "1.0.0"
backend = "xmake"
main_target = "hello"

[profiles.debug]

[profiles.release]
cppstd = 23

[profiles.release-debug-info]

[targets.hello]
kind = "executable"
sources = ["src/*.cpp"]
```

### Генерация и диагностика

`almond project generate` записывает управляемые файлы и перечень `.almond/generated.json`. Храните их вместе с манифестом в Git. `almond project generate --check` возвращает список расхождений без записи файлов. Если изменили управляемый файл вручную, перенесите свои правила в отдельное расширение и используйте `--restore-generated` после просмотра изменений. Этот параметр позволяет восстановить файлы, уже перечисленные в перечне генерации.

### Нативная сборка

`almond deps sync --backend xmake --profile debug` подготавливает Conan-граф, профили хоста и сборки и метаданные Xmake. Если требуется прямая работа с инструментами или сборка из IDE, используйте эти же входы. Прямой вызов Conan получает оба профиля и `conan.lock`. Профиль хоста содержит выбранный сборщик, имя профиля из манифеста, опции проекта, стандарт и CRT. Xmake получает каталог с `almond-managed.json` через `--almond_conan_dir` и использует toolchain из `almond-toolchain.json`. Перед запуском Xmake в отдельном процессе активируйте `conanbuild.bat` из того же каталога. Для Bazel подготовьте отдельный каталог с `--backend bazel` и активируйте сохранённый Conan скрипт `almond-managed-env.bat`.

Нативные точки входа используют Python из Conan-окружения. В нём должны оставаться доступны Conan и подготовленные пакеты. Для упаковки также нужен сборщик, выбранный в `package.backend`. При прямом запуске Bazel передайте параметры host-конфигурации из отчёта подготовки через установленный скрипт `scripts/bazel.py` с `--workspace`, `--configuration`, `--conan-dir` и `--require-lock`. В отчёте `almond deps sync` путь для `--configuration` записан в `profiles.selection`.

При расхождении манифеста запустите генерацию, затем повторите подготовку нужного профиля. При несовпадении CRT, опций или Conan-графа повторите подготовку и передайте сборщику каталог этого профиля.

### Упаковка и решения

`almond package create --profile <профиль>` вызывает сборщик из `package.backend` и устанавливает артефакты активных `package.components`. Потребитель указывает Conan-компоненты и опции соответствующего бинарника. Изменение ABI, состава пакета или сборщика упаковки даёт отдельный Conan package ID.

```powershell
almond ide generate visual-studio
almond ide open rider
```

Для управляемого проекта решение находится под `build/rider/<сборщик>/<вариант>/`. Оно содержит конфигурации всех профилей. Для нового набора проектов передайте `--targets` со списком идентификаторов из `[targets.*]`. Перегенерация сохраняет идентификаторы существующих проектов и файлы пользовательских настроек. `--working-dir` и повторяемый `--run-arg` задают параметры Run и Debug. После изменения манифеста или lock-файла повторите `almond ide generate`.

### Именованные конфигурации запуска

В `schema = 2` можно добавить к минимальному манифесту такие таблицы. В примере рабочий каталог `input` должен существовать к моменту запуска. Поля `working_dir` и `args` можно опустить, чтобы использовать корень проекта и пустой список аргументов.

```toml
[launch.smoke]
target = "hello"
working_dir = "input"
args = ["--input", "sample with spaces.txt"]

[ide]
solution_dir = "."
```

```powershell
New-Item -ItemType Directory -Force input | Out-Null
almond project generate
almond build run --backend bazel --profile release --launch smoke
almond ide generate visual-studio --launch smoke
almond ide open rider --launch smoke
```

`target` должен обозначать исполняемую или тестовую цель. В терминале цель должна быть активна в выбранном профиле, а в IDE запуск доступен в каждой конфигурации, где цель активна. Если указан `--targets`, включите в список цель запуска. Аргументы передаются отдельными строками. `--solution-dir <каталог>` переопределяет `[ide].solution_dir` для одного вызова. Рабочий каталог и каталог решения задаются относительно корня проекта. [Размещение и нативные действия IDE](solutions.md)

### Зависимости и закрепления

При инициализации `almond` создаёт `conan.lock` и, если включён Bazel, `MODULE.bazel.lock`. `deps add` записывает требование в `almond.toml`, обновляет управляемые файлы и расширяет Conan lock, когда уже закреплённые версии и ревизии совместимы. Укажите `--target`, чтобы связать Conan-пакет с конкретной целью, и `--visibility public`, чтобы включить его компонент в публичный интерфейс. Повторный вызов для другой компоненты добавляет привязку к тому же требованию.

```powershell
almond deps add almond-manifest-values/1.0 --target math --component constants --visibility public --offline
almond deps add almond-manifest-values/1.0 --target math --component scale --offline
$review = almond deps update almond-manifest-values --preview --offline | ConvertFrom-Json
almond deps lock apply $review.id
```

`deps update` и операции, меняющие закреплённую ревизию, требуют подтверждения. Сборка использует действующий lock. Для инфраструктурных модулей Bazel используйте `deps bzlmod check` и `deps bzlmod update --preview` с последующим `deps bzlmod apply <id>`.

`deps vendor add vendor/my-library --target math` принимает локальный `conanfile.py` с экспортируемыми исходниками и интерфейсами. Компилируемому пакету нужен `xmake.lua` или `BUILD.bazel`. Для подключения Git submodule используйте `deps editable add <url> --conan-ref name/version --target math`. Обе команды поддерживают те же параметры привязки `--component` и `--visibility`. Локальные регистрации Conan можно переключать командами `deps editable enable` и `deps editable disable`.

### Инициализация и переход

`almond project init demo --backend xmake --cppstd 23 --kind library` создаёт управляемый проект со `schema = 2`, начальные файлы и lock. Для выбора нескольких сборщиков используйте `--also-backend`. Флаг `--native` выбирает прежний шаблон, а обычный `project adopt` сохраняет нативные определения существующего проекта.

В `schema = 2` можно опустить `mode` у `debug`, `release` и `release-debug-info`. Для других имён укажите режим явно, например `[profiles.release-ffi]` с `mode = "release"`. Явное поле имеет приоритет и для стандартного имени.

Чтобы перейти со `schema = 1` на `schema = 2`, сначала выполните `almond project profile list` и выпишите фактические режимы. Без `mode` профиль `release` в `schema = 1` означает `debug`. Чтобы сохранить его поведение после перехода, запишите `mode = "debug"`. У произвольных профилей также запишите фактический режим, если поле отсутствует. Затем измените значение `schema`, выполните `almond project generate` и `almond project generate --check` и сверьте `project profile list` с исходным выводом.

Для перехода существующего проекта подготовьте отдельный `candidate.toml`, а рукописные правила вынесите в файлы расширений. Предварительный просмотр показывает пути, переходящие под управление, и ID для подтверждения.

```powershell
almond project adopt --managed --manifest candidate.toml
$migrationId = Read-Host 'ID из отчёта о миграции'
almond project adopt --managed --manifest candidate.toml --apply $migrationId
```

`almond project adopt --managed --rollback <ID>` восстанавливает прежние файлы из локальной записи перехода. Если эти файлы после перехода изменились, команда попросит сначала разобраться с изменениями.

### Рукописные расширения

Выберите таблицу `[extensions.<имя>]` с полем `backend` или вложенную таблицу инструмента, например `[xmake.extensions.<имя>]`. Укажите путь и символ правила. Пути `path` и `inputs` считаются от корня проекта. `targets` ссылается на идентификаторы из таблицы целей. `when` задаёт условия активации. Если условие отключает все указанные цели, привязка для данного профиля пропускается. Храните файлы правил и их исходные входы в Git. Генератор владеет путями из `.almond/generated.json`, а рукописные файлы и нативные подпакеты остаются под управлением проекта. Расширение может добавлять действия и результаты. Вид цели, стандарт, опции и переносимые компоненты задаёт манифест.

#### Conan

Conan экспортирует модуль и его входы вместе с исходниками. На стадии `package` функция получает выходной каталог `res/almond/<имя-расширения>` внутри пакета. На стадии `generate` выходы записываются под `extensions/<имя-расширения>` в каталоге генераторов. Функция получает словарь с ключами `source`, `inputs`, `output`, `outputs`, `profile`, `options` и `targets`. Сохраните объявленные `outputs` относительно выходного каталога. Профиль, опции и цели доступны для чтения.

```toml
[extensions.package-notes]
backend = "conan"
path = "extensions/package_assets.py"
symbol = "install_notes"
stage = "package"
targets = ["math"]
inputs = ["extensions/notes.txt"]
outputs = ["notes.txt"]
```

`install_notes` копирует объявленный вход в пакет. [Модуль примера Almond Math](../../examples/qualification/managed-almond-math/extensions/package_assets.py)

#### Xmake

Xmake включает Lua-файл и добавляет указанное правило к выбранной цели. Правилу доступны `target:values("almond.extension.<имя>.inputs")`, `directory` и `outputs` с тем же префиксом. `directory` указывает на каталог генерации этой цели и профиля. Выходы C и C++ компилирует сама цель. Создайте их до компиляции и сохраняйте время файла, когда его содержимое совпадает с прежним. Нативная проверка сверяет тип цели, стандарт и переносимый публичный интерфейс.

```toml
[extensions.math-codegen]
backend = "xmake"
path = "extensions/xmake_codegen.lua"
symbol = "almond.math_codegen"
targets = ["math"]
inputs = ["extensions/value.cpp.in"]
outputs = ["value.cpp"]
```

Правило копирует шаблон в каталог генерации. Результат входит в библиотеку `math`. [Lua-правило Almond Math](../../examples/qualification/managed-almond-math/extensions/xmake_codegen.lua) · [Входной файл](../../examples/qualification/managed-almond-math/extensions/value.cpp.in) · [Генерация исходников в Xmake](https://xmake.io/examples/configuration/autogen.html)

#### Bazel

Bazel загружает макрос из указанного пакета и вызывает его в пакете целевой библиотеки. Макрос получает структуру с полями `extension`, `target`, `name`, `package`, `inputs`, `sources` и `resources`. Используйте `inputs` для описания исходных входов и указывайте их метки в `srcs` или `tools` нативного правила. Метки из `sources` входят в компиляцию, а `resources` доставляются в runfiles потребителей. Макрос может объявлять собственные правила с уникальными именами.

```toml
[extensions.bazel-codegen]
backend = "bazel"
path = "extensions/bazel_codegen.bzl"
symbol = "math_codegen"
targets = ["math"]
inputs = ["extensions/value.cpp.in", "extensions/notes.txt"]
sources = ["//:generated_value.cpp"]
resources = ["//extensions:notes.txt"]
```

Пакет `//extensions` открывает входы для `genrule` и потребителей ресурса. [BUILD.bazel примера](../../examples/qualification/managed-almond-math/extensions/BUILD.bazel) · [Макрос Almond Math](../../examples/qualification/managed-almond-math/extensions/bazel_codegen.bzl) · [Проверка runfiles](../../examples/qualification/managed-almond-math/consumers/check_resource.cpp) · [Справочник Bazel по genrule](https://bazel.build/reference/be/general#genrule)

Сценарии и границы проведённых проверок описаны в [отчёте о квалификации](../qualification/managed-project-qualification.md).

## Ограничения

Управляемая модель задаёт переносимую структуру целей и публичного интерфейса. Рукописные правила используют разрешённые входы и выходы своей стадии. Для схемы 1 именованный запуск и `[ide]` недоступны. При переключении бэкенда и профиля используйте их собственные подготовленные метаданные. [Типы полей и ограничения модели](../reference/almond-toml.md#ограничения)
