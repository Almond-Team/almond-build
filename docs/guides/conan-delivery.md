# Проверка Conan-поставки

## Введение

Тестовая библиотека `almond-qual-native` использует `almond-qual-private` и экспортирует C++-модуль. Два потребителя используют одни и те же ревизии из `examples/consumer/conan.lock`. Conan выбирает бинарники по отдельным host- и build-профилям. Xmake выпускает архивы, оба сборщика компилируют модуль из исходников пакета для своего профиля. [Подготовка Windows](windows-setup.md) · [Пример Xmake](conan-xmake.md) · [Пример Bazel](conan-bazel.md)

## Выбор режима сборки пакетов

При разработке `almond deps sync --profile debug` и обычный `almond build` разрешают Conan собрать отсутствующие бинарники. Явный `--build-missing` сохраняет это поведение. Для проверки готовности используйте `--no-build-missing`. С `--offline` Conan пропускает remotes, но сборка по-прежнему требует доступных исходников и инструментов. Для сборки зарегистрированных editable используйте только `--build-editable` без флагов выбора недостающих пакетов.

```powershell
almond deps sync --profile debug
almond build configure --profile debug --offline --no-build-missing
almond build --profile debug --build-editable
almond ide generate rider --profile debug --no-build-missing
```

В пакетном CI `probe` проверяет наличие бинарников в строгом режиме. Только `build-approved` создаёт одобренные пакеты. В `packaged` CLI и команды Build и Rebuild экспортированных проектов требуют готовых бинарников из проверенного архива. Режим не меняет lock или выбор профиля.

## Маршрут поставки

Для managed-проекта начните с требований в `almond.lua` или отдельного `dependencyfile`. У нативного проекта источником служит рецепт `conanfile.py`. `almond deps sync --profile debug` подготавливает активную конфигурацию с её lock. Для управляемой правки проверьте кандидат от `deps add`, `remove` или `update`, затем примените его через `deps lock apply <id>`. Далее приведён также маршрут прямой работы с инструментами из checkout. [Схема требований](../reference/almond-lua.md#conan-и-системные-зависимости) · [Команды зависимостей](../reference/cli.md#deps)

Сначала проверьте доступность пакетов по lock, затем восстановите пакетный кеш и проверьте независимого потребителя. Для пересмотра версий создайте отдельный кандидат lock. Для работы с исходниками зарегистрируйте submodules в локальном Conan-кеше. [Команды зависимостей и пакетов](../reference/cli.md#deps)

## Проверка готовых пакетов

Проверьте доступность графа для выбранного профиля до сборки. `--offline` ограничивает Conan локальным кешем. После аудита собирайте только те пакеты, выпуск которых утверждён.

```powershell
almond deps list --profile debug --offline
almond --workspace $producer package create --profile debug --offline
almond package cache export build/delivery/packages.tgz --reference '*#*:*#*'
almond --conan-home build/consumer-cache package cache import build/delivery/packages.tgz
almond --conan-home build/consumer-cache build --profile debug --offline
```

В рабочей копии сценарий `package_cell` выполняет фазы `probe`, `build-approved` и `packaged` в разных каталогах отчётов. Задайте фазу через `ALMOND_QUALIFICATION_PACKAGE_PHASE`. Для второй и третьей фаз передайте предыдущие артефакты через `ALMOND_QUALIFICATION_PACKAGE_INPUT`. Сверяйте Conan reference, RREV, package ID и PREV в отчётах до и после импорта. [Подготовка Rust-сценария](../development/setup.md#нативная-проверка-windows) · [Фазы и переменные в CI](../../.github/workflows/windows-package-cell.yml)

## Подготовка обновления lock-файла

```powershell
$candidate = almond deps lock preview | ConvertFrom-Json
$candidate
almond deps lock apply $candidate.id
almond deps list --profile debug
```

Просмотрите изменения по всем профилям до применения. Уточняющие примеры приведены в [справочнике зависимостей](../reference/cli.md#deps).

## Переключение на Git submodules

Объявите в продукте те же Conan-ссылки в `conanfile.py` и добавьте репозитории зависимостей как Git submodules. Сохраните в корне продукта `almond-editables.json`.

```json
{
  "almond-qual-private/0.1": "vendor/private",
  "almond-qual-native/0.1": "vendor/native"
}
```

Подготовьте отдельный Conan-кеш для каждого checkout. Импортируйте готовые пакеты перед первой проверкой.

```powershell
almond --conan-home build/conan-home package cache import $archive
almond --conan-home build/conan-home deps editable enable
almond --conan-home build/conan-home deps editable status
almond --conan-home build/conan-home build --profile debug --build-editable --offline
almond --conan-home build/conan-home deps editable disable
almond --conan-home build/conan-home build --profile debug --offline
```

`--build-editable` передаёт Conan явное поручение собрать зарегистрированные зависимости в порядке графа. Сценарий `editable_consumers` проверяет Debug и Release, изменение приватной библиотеки, восстановление готовых пакетов и независимость регистраций двух копий. [Проверка editable в CI](../../.github/workflows/windows-package-cell.yml)

## Windows CI

Тег `v*` запускает пакетную проверку MSVC C++20 Release с динамическим CRT. Ручной запуск с `full` проверяет три базовых режима для MSVC и clang-cl с C++20 и C++23 и добавляет опциональную ячейку MSVC C++20 Release со статическим CRT. Ручной запуск без `full` проверяет четыре Debug-ячейки. Сценарий editable выполняется в ячейке MSVC C++20 Debug. Сводка выводит опциональную ячейку отдельно и отмечает недоступность нативной Windows 10 на размещённом Windows Server. [Матрица](../../.github/workflows/windows-qualification.yml) · [Образ раннера](https://github.com/actions/runner-images/blob/main/images/windows/Windows2025-Readme.md)

На pull request и тегах отдельно выполняются `quality`, тесты MSVC C++20 и clang-cl C++23. Ручной запуск этого workflow проверяет все четыре сочетания компилятора и стандарта. Санитайзеры, coverage и проверка запуска бенчмарков доступны по ручному запуску своих workflow. [Тесты и качество](../../.github/workflows/windows-quality.yml) · [Санитайзеры](../../.github/workflows/windows-instrumentation.yml) · [Бенчмарки](../../.github/workflows/windows-benchmarks.yml)

Раннер использует системный MSVC и SDK из manifest. Для LLVM берётся подходящая установка или закреплённый архив с проверкой SHA-256. Пакетный и editable сценарии используют разные кеши и задания. Обязательная пакетная проверка запускает тестовый модуль и выполняет сборку двух сгенерированных решений через MSBuild. Пакеты и отчёты сохраняются как артефакты прогона. [Задания проверки](../../.github/workflows/windows-package-cell.yml) · [Расположение манифеста инструментов](../development/setup.md#расположение-ресурсов)

## Ограничения

Результат проверки привязан к профилю, ревизии рецепта, идентификатору и бинарной ревизии пакета. Для воспроизведения нужны совпадающие профили, оба lock-файла при использовании Bazel и соответствующие архивы. Итоговый пакет проверяется в отдельном Conan-кеше без активных editable-регистраций.
