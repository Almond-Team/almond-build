# Подключение Almond Build к существующему проекту

## Введение

Оба примера используют существующую цель `vector_demo` с исходником `src/main.cpp`. Conan добавляет Eigen 5.0.1, а программа проверяет, что норма вектора `(3, 4)` равна пяти. Выполняйте шаги выбранного сборщика в корне его проекта. Понадобятся установленный `almond` и подготовленные MSVC, Windows SDK и LLVM. [Сборка и установка CLI](cli.md#сборка-и-установка-команды-almond-из-wheel)

Обычный `almond project adopt` регистрирует существующие определения Conan и сборщика. Для нового проекта `almond project init` создаёт управляемый манифест по умолчанию. Новый проект с редактируемыми определениями можно создать командой `almond project init demo-native --native --backend xmake --cppstd 20 --kind app`. Чтобы передать существующие файлы под управление генератора, используйте отдельную миграцию с предварительным просмотром. [Миграция в управляемый режим](managed-project.md#инициализация-и-переход)

## Что делает `project adopt`

1. Проверяет наличие рецепта Conan и файла выбранного сборщика. Для Xmake это `xmake.lua`, для Bazel — `MODULE.bazel`.
2. Записывает `almond.toml` со сборщиком, стандартом, типом проекта и базовыми профилями. Для уже зарегистрированного проекта сверяет переданные параметры с конфигурацией. Дополняет правила игнорирования сгенерированных файлов.
3. Экспортирует интеграционный рецепт из установки CLI в локальный Conan-кеш проекта. Создаёт `conan.lock` по профилям проекта или проверяет существующий lock. Для Bazel создаёт или проверяет `MODULE.bazel.lock`.

Файлы рецепта, цели и адаптеры подготовьте до вызова `adopt`. Сборку выполняет `almond build`. Команда устанавливает пакеты по lock и подготавливает профильные метаданные в `build/conan/`. В Git храните `almond.toml`, исходники, рецепт, файлы сборщика и lock-файлы. После обновления установки CLI сверяйте закреплённую ревизию `python_requires` с версией интеграционного рецепта.

В этих примерах `requires` редактируется в `conanfile.py`. Чтобы передать управление требованиями CLI, подготовьте `almond-requires.json` с массивами `host` и `build`, прочитайте их в `requirements()` и `build_requirements()` и передайте `--manage-requirements` при `project adopt`. [Расположение шаблона управляемого Conan-рецепта](../development/setup.md#расположение-ресурсов)

## Примеры

Для повторения проверки используйте такой `src/main.cpp`.

```cpp
#include <Eigen/Core>
#include <iostream>

int main()
{
    const Eigen::Vector2d vector(3.0, 4.0);
    std::cout << "Eigen norm: " << vector.norm() << '\n';
    return vector.norm() == 5.0 ? 0 : 1;
}
```

### Xmake

**Шаг 1. Подключите интеграционный рецепт в `conanfile.py`.** Добавьте `python_requires`, вызов `xmake_layout` и генераторы `XmakeToolchain` и `XmakeDeps`. В примере `requires` объявляет Eigen, а `XmakeDeps` передаёт интерфейс пакета в Xmake. Сохраните остальные требования своего рецепта и имеющуюся логику `layout()` и `generate()`, если она нужна другим генераторам.

```python
from conan import ConanFile


class VectorDemo(ConanFile):
    name = "vector-demo"
    version = "0.1.0"
    settings = "os", "arch", "compiler", "build_type"
    requires = "eigen/5.0.1"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("eigen",)).generate()
```

**Шаг 2. Подключите метаданные Conan в `xmake.lua`.** Объявите параметр `almond_conan_dir` и подключите из него `almond-conan.lua`. Добавьте правило `almond.conan` и выбор компонента в уже существующую цель. `almond build` передаст путь для выбранного профиля автоматически.

```lua
set_project("vector-demo")
add_rules("mode.debug", "mode.release", "mode.releasedbg")

option("almond_conan_dir")
set_description("Directory prepared by the selected Conan profiles")
option_end()

local metadata = get_config("almond_conan_dir")
if metadata then
    includes(path.join(metadata, "almond-conan.lua"))
end

target("vector_demo")
set_kind("binary")
add_files("src/main.cpp")
add_rules("almond.conan")
set_values("almond.conan.components", "eigen")
target_end()
```

**Шаг 3. Зарегистрируйте проект и запустите цель.** `env setup` покажет путь к Xmake. Добавьте его каталог в `PATH` текущего окна PowerShell.

```powershell
$tools = almond env setup --backend xmake --json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Almond toolchain setup failed' }
$env:Path = "$(Split-Path -Parent $tools.tools.xmake.path);$env:Path"
almond project adopt --backend xmake --cppstd 20 --kind app
almond build run --target vector_demo --build-missing
```

### Bazel

**Шаг 1. Подключите `AlmondBazelDeps` в `conanfile.py`.** Генератор записывает описания C++-пакетов для Bazel и параметры выбранного Conan-профиля.

```python
from conan import ConanFile


class VectorDemo(ConanFile):
    name = "vector-demo"
    version = "0.1.0"
    settings = "os", "arch", "compiler", "build_type"
    requires = "eigen/5.0.1"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def layout(self):
        self.folders.generators = "build/conan"

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.AlmondBazelDeps(self).generate()
```

**Шаг 2. Добавьте адаптер Conan и совместимые патчи `rules_cc`.** Возьмите их из той же установки CLI. Переменная `$cliEnv` указывает на каталог Python-окружения из инструкции установки. Адаптер читает подготовленный CLI список пакетов для текущего профиля. Добавьте строку `build` в `.bazelignore`, чтобы Bazel пропускал локальные артефакты и кеши при поиске целей.

```powershell
$share = Join-Path $cliEnv 'share\almond-build'
Copy-Item -LiteralPath (Join-Path $share 'templates\almond-conan.bzl.in') -Destination .\almond-conan.bzl
Copy-Item -Path (Join-Path $share 'patches\rules_cc-*.patch') -Destination .
```

**Шаг 3. Объявите Conan-репозиторий в `MODULE.bazel`.** Сохраните имя и версию своего модуля. Объедините существующие объявления `rules_cc`, `platforms` и `cc_configure` с настройками примера. Вызов `almond_package` связывает Bazel-репозиторий `@eigen` с пакетом Eigen из выбранного Conan-графа.

```starlark
module(name = "vector_demo", version = "0.1.0")

bazel_dep(name = "rules_cc", version = "0.2.25")
bazel_dep(name = "platforms", version = "1.1.0")

single_version_override(
    module_name = "rules_cc",
    patch_strip = 1,
    patches = [
        "//:rules_cc-msvc-utf8.patch",
        "//:rules_cc-clang-cl-modules.patch",
    ],
    version = "0.2.25",
)

cc_configure = use_extension("@rules_cc//cc:extensions.bzl", "cc_configure_extension")
use_repo(cc_configure, "local_config_cc")

almond_package = use_repo_rule("//:almond-conan.bzl", "almond_package")
almond_package(name = "eigen", package_name = "eigen")
```

**Шаг 4. Добавьте зависимость и платформы в корневой `BUILD.bazel`.** Добавьте `@eigen//:eigen` в `deps` существующей цели. Метки `//:msvc` и `//:clang_cl` выбираются CLI по профилю. Если проект уже объявляет такие платформы, проверьте их ограничения.

```starlark
load("@rules_cc//cc:cc_binary.bzl", "cc_binary")

cc_binary(
    name = "vector_demo",
    srcs = ["src/main.cpp"],
    deps = ["@eigen//:eigen"],
)

platform(
    name = "msvc",
    constraint_values = [
        "@platforms//cpu:x86_64",
        "@platforms//os:windows",
        "@rules_cc//cc/private/toolchain:msvc",
    ],
)

platform(
    name = "clang_cl",
    constraint_values = [
        "@platforms//cpu:x86_64",
        "@platforms//os:windows",
        "@rules_cc//cc/private/toolchain:clang-cl",
    ],
)
```

**Шаг 5. Зарегистрируйте проект и запустите цель.**

```powershell
almond project adopt --backend bazel --cppstd 20 --kind app
almond build run --target //:vector_demo --build-missing
```

Оба примера выводят `Eigen norm: 5`. В автономной среде заранее заполните кеш Conan и, для Bazel, кеш сборщика и реестра. Тогда к `project adopt` и `build run` можно добавить `--offline`.

## Ограничения

Рецепт и файл сборщика должны существовать до вызова `project adopt`. Для повторного запуска без сети нужны кеш совместимых Conan-пакетов и, у Bazel, кеш сборщика и Bzlmod. При переходе в управляемый режим сначала запустите `project adopt --managed --manifest <файл>`, изучите план и примените указанный ID. [Синтаксис команд регистрации](../reference/cli.md#project)
