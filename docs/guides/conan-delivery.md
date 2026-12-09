# Проверка Conan-поставки

## Введение

Тестовая библиотека `almond-qual-native` использует `almond-qual-private` и экспортирует C++-модуль. Два потребителя используют одни и те же ревизии из `examples/qualification/consumer/conan.lock`. Conan выбирает бинарники по отдельным host- и build-профилям. Xmake выпускает архивы, оба сборщика компилируют модуль из исходников пакета для своего профиля. [Подготовка Windows](windows-setup.md) · [Пример Xmake](conan-xmake.md) · [Пример Bazel](conan-bazel.md)

## Маршрут поставки

Для managed-проекта начните с требований в `almond.lua` или отдельного `dependencyfile`. У нативного проекта источником служит рецепт `conanfile.py`. `almond deps sync --profile debug` подготавливает активную конфигурацию с её lock. Для управляемой правки проверьте кандидат от `deps add`, `remove` или `update`, затем примените его через `deps lock apply <id>`. Далее приведён также маршрут прямой работы с инструментами из checkout. [Схема требований](../reference/almond-lua.md#conan-и-системные-зависимости) · [Команды зависимостей](../reference/cli.md#deps)

Сначала проверьте доступность пакетов по lock, затем восстановите пакетный кеш и проверьте независимого потребителя. Для пересмотра версий создайте отдельный кандидат lock. Для работы с исходниками зарегистрируйте submodules в локальном Conan-кеше. [Команды зависимостей и пакетов](../reference/cli.md#deps)

## Воспроизведение пакетной сборки

Выполните команды из корня репозитория с Python из окружения Conan. Используйте короткий путь под `build/q/` для результатов Xmake и Bazel. Для повторного прогона укажите новые каталоги.

```powershell
$python = (Get-Command python.exe).Source
$profile = & $python -B scripts/doctor.py --toolchain-only --write-profiles `
    --compiler msvc --cppstd 20 --mode debug | ConvertFrom-Json
$profileDir = $profile.profiles.directory
$msbuild = Join-Path $profile.msvc.installation 'MSBuild/Current/Bin/amd64/MSBuild.exe'

& $python -B tests/qualification/verify_delivery.py probe --work build/q/ship/a `
    --profile-dir $profileDir --allow-missing
& $python -B tests/qualification/verify_delivery.py build-approved --work build/q/ship/b `
    --profile-dir $profileDir --probe build/q/ship/a/report/availability.json
$archive = 'build/q/ship/b/report/packages.tgz'
& $python -B tests/qualification/verify_delivery.py probe --work build/q/ship/r `
    --profile-dir $profileDir --archive $archive
& $python -B tests/qualification/verify_delivery.py packaged --work build/q/ship/u `
    --profile-dir $profileDir --archive $archive `
    --binaries build/q/ship/b/report/binaries.json --msbuild $msbuild
```

Начальный кеш содержит рецепты примера. В нём `conan install --build=never` показывает `missing-binary` с точными ID. `--allow-missing` позволяет передать этот результат в отдельное задание сборки утверждённых пакетов. После восстановления архива в новом кеше повторный аудит должен показать `available` для тех же ID. `graph-error` означает сбой разрешения рецептов и останавливает проверку. Каждый профиль сохраняется рядом с исходным JSON-графом и журналами.

Прогоните `debug`, `release-debug-info` и `release` с тем же lock-файлом и своими каталогами. Для отчёта о выпуске сохраните `delivery.json` с полными Conan-ссылками `name/version#RREV:ID#PREV`, `conan.lock` и отдельный `MODULE.bazel.lock`. Проверка запускает оба Bazel-потребителя с `--lockfile_mode=error` после записи Bzlmod lock-файла.

## Подготовка обновления lock-файла

Экспортируйте предлагаемую ревизию в отдельный Conan-кеш, содержащий и текущие ревизии. Передайте все проверяемые каталоги профилей.

```powershell
& $python -B scripts/conan_lock.py --home $env:CONAN_HOME `
    --consumer examples/qualification/consumer --lockfile examples/qualification/consumer/conan.lock `
    --profile-dir $profileDir --output build/q/lock-review
```

Для нескольких профилей повторите `--profile-dir`. Для проверки нового состояния заданного remote добавьте `--remote <имя>`. `changes.json` показывает версии, опции, настройки, ревизии и бинарную доступность. В `before.json` и `after.json` сохраняются полные графы каждого профиля. После проверки `candidate.lock` замените рабочий lock-файл и повторите аудит доступности.

## Переключение на Git submodules

Объявите в продукте те же Conan-ссылки в `conanfile.py` и добавьте репозитории зависимостей как Git submodules. Сохраните в корне продукта `almond-editables.json` с точными ссылками и путями.

```json
{
  "almond-qual-private/0.1": "vendor/private",
  "almond-qual-native/0.1": "vendor/native"
}
```

Инициализируйте submodules в чистой копии через `git submodule update --init --recursive`. Задайте `$workspace` абсолютным путём к продукту. Подготовьте локальный Conan-кеш с закреплённым `almond-build` и готовыми пакетами. Для примера его можно заполнить через `conan cache restore`.

```powershell
$env:CONAN_HOME = Join-Path $workspace 'build/conan-home'
conan cache restore $archive

& $python -B scripts/conan_workspace.py enable --workspace $workspace
conan build $workspace -pr:h "$profileDir/host.profile" -pr:b "$profileDir/build.profile" `
    --lockfile "$workspace/conan.lock" --no-remote --build=editable -of "$workspace/build/use"

& $python -B scripts/conan_workspace.py disable --workspace $workspace
conan build $workspace -pr:h "$profileDir/host.profile" -pr:b "$profileDir/build.profile" `
    --lockfile "$workspace/conan.lock" --no-remote --build=editable -of "$workspace/build/use"
```

`status` показывает регистрации выбранной копии. Conan собирает editable-зависимости в порядке графа и потребляет заголовки и модульные интерфейсы из submodules. Каталоги бинарников содержат режим и идентификатор профиля. При пропуске нужной сборки диагностика указывает Conan-ссылку, имя файла и ожидаемый каталог. Для релизной сборки восстановите кеш в новом окружении и выполните `conan install --build=never` с явными профилями и lock-файлом.

Проверочный сценарий создаёт два чистых checkout с Git submodules. Он выполняет Debug и Release, меняет реализацию приватной библиотеки и проверяет результат у конечного потребителя. После отключения регистрации в первой копии та же команда снова использует готовый пакет, а вторая копия сохраняет свои регистрации.

```powershell
$release = & $python -B scripts/doctor.py --toolchain-only --write-profiles `
    --compiler msvc --cppstd 20 --mode release | ConvertFrom-Json
& $python -B tests/qualification/verify_editable.py --work build/q/editable `
    --profile-dir $profileDir --release-profile-dir $release.profiles.directory --archive $archive
```

## Windows CI

Тег `v*` запускает пакетную проверку MSVC C++20 Release с динамическим CRT. Ручной запуск с `full` проверяет три базовых режима для MSVC и clang-cl с C++20 и C++23 и добавляет опциональную ячейку MSVC C++20 Release со статическим CRT. Ручной запуск без `full` проверяет четыре Debug-ячейки. Сценарий editable выполняется в ячейке MSVC C++20 Debug. Сводка выводит опциональную ячейку отдельно и отмечает недоступность нативной Windows 10 на размещённом Windows Server. [Матрица](../../.github/workflows/windows-qualification.yml) · [Образ раннера](https://github.com/actions/runner-images/blob/main/images/windows/Windows2025-Readme.md)

На pull request и тегах отдельно выполняются `quality`, тесты MSVC C++20 и clang-cl C++23. Ручной запуск этого workflow проверяет все четыре сочетания компилятора и стандарта. Санитайзеры, coverage и проверка запуска бенчмарков доступны по ручному запуску своих workflow. [Тесты и качество](../../.github/workflows/windows-quality.yml) · [Санитайзеры](../../.github/workflows/windows-instrumentation.yml) · [Бенчмарки](../../.github/workflows/windows-benchmarks.yml)

Раннер использует системный MSVC и SDK из manifest. Для LLVM берётся подходящая установка или закреплённый архив с проверкой SHA-256. Пакетный и editable сценарии используют разные кеши и задания. Обязательная пакетная проверка запускает тестовый модуль и выполняет сборку двух сгенерированных решений через MSBuild. Пакеты и отчёты сохраняются как артефакты прогона. [Задания проверки](../../.github/workflows/windows-package-cell.yml) · [Расположение манифеста инструментов](../development/setup.md#расположение-ресурсов)

## Ограничения

Результат проверки привязан к профилю, ревизии рецепта, идентификатору и бинарной ревизии пакета. Для воспроизведения нужны совпадающие профили, оба lock-файла при использовании Bazel и соответствующие архивы. Итоговый пакет проверяется в отдельном Conan-кеше без активных editable-регистраций.
