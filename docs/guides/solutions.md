# Решения для Rider и Visual Studio

## Введение

Almond строит решение из текущего профиля, целей и метаданных выбранного backend. Build, Rebuild, Clean и именованный запуск используют согласованную конфигурацию Conan и сборщика. [Справочник IDE](../reference/cli.md#ide)

## Генерация через `almond`

Из корня зарегистрированного проекта выполните:

```powershell
almond ide generate visual-studio --solution-format slnx --database build/compile_commands.json
almond ide generate rider --solution-format sln --solution-dir .
```

По умолчанию Visual Studio получает `.slnx`, Rider — `.sln`. `--solution-dir` размещает решение по пути от workspace. Проекты и служебные входы могут оставаться в `build/rider/`. В результат входят реальные пути и идентификатор сохранённого запроса.

В решение по умолчанию входят конфигурации всех профилей. `--profile debug` экспортирует один профиль. `--targets editor assets` выбирает несколько точных целей вместе с зависимостями. В нативном Xmake указывайте имена, в нативном Bazel — метки, например `//:editor`. Другой способ отбора — `--target-query "kind=executable,group=Tools/**"`. Для каждого профиля CLI получает метаданные в выбранном backend и передаёт модели кода источники, include-пути, defines, сгенерированные файлы и стандарт C++.

Управляйте составом из Lua. В workspace `solutionitems { "almond.lua", ".editorconfig" }` добавляет глобальные файлы. `ideproject("Docs", "tools/docs.vcxproj", { group = "Tools", build = false })` подключает существующий проект MSBuild. В целях `projectgroup "Libraries/Core"` задаёт виртуальную папку, `buildinide(false)` исключает проект из Build Solution. `.vcxproj.filters` описывает расположение файлов и пустые объявленные папки. `projectguids` позволяет явно задать GUID, когда этого требует стабильная идентификация.

Build и Rebuild выполняют сборку выбранного профиля, Clean очищает соответствующие выходы. Выберите конфигурацию решения, соответствующую профилю. Отдельная цель **Refresh Solution** повторяет сохранённый запрос экспорта. Она предназначена для обновления набора проектов, фильтров и подключённой базы компиляции. Из терминала эквивалентный маршрут — `almond ide refresh` или `almond ide refresh --request <id>`. При `almond ide watch --request <id> --format ndjson` проверка входов выполняется после изменений файлов. Удаления, добавления и редакторское сохранение через rename учитываются при пересчёте. При ошибке остаётся последний успешный экспорт. Изменения открытой модели загружает сама IDE. [Схема IDE в Lua](../reference/almond-lua.md#решение-и-запуск)

### Именованный запуск с окружением

Объявите `launch "smoke"` и `launch_target` в Lua. При экспорте укажите `--launch smoke`. Цель должна входить в решение и быть активной в выбранном профиле.

```powershell
$export = almond ide generate rider --launch smoke | ConvertFrom-Json
almond ide run --solution $export.solution --profile debug
almond ide debug rider --solution $export.solution --profile debug
```

CLI передаёт аргументы и переменные запуска отдельными значениями. `ide debug` подключает нативный отладчик перед выполнением программы. Для уже открытого решения выставьте точку останова и запустите команду с тем же уровнем прав. Для Visual Studio укажите `visual-studio` при генерации и отладке. [Объявление launch](managed-project.md#именованные-конфигурации-запуска)

## Примеры прямой генерации

### Прямая генерация из подготовленных входов

Подготовьте нужные Conan-профили и соберите примеры по инструкциям для [Xmake](conan-xmake.md) и [Bazel](conan-bazel.md). Для каждой комбинации профиля и сборщика создаётся отдельное решение.

```powershell
$xmakeMetadata = (Get-ChildItem -LiteralPath build/q/consumer/build/conan -Recurse `
    -Filter almond-toolchain.json | Select-Object -First 1).DirectoryName
& $python -B scripts/solutions.py xmake --workspace examples/qualification/consumer `
    --conan-dir $xmakeMetadata

& $python -B scripts/solutions.py bazel --workspace $stage --configuration $profile.profiles.selection `
    --conan-dir "$stage/build/conan" --output-user-root build/q/bazel-out `
    --target //:consumer --target //:module_consumer
```

Xmake генерирует проект через `vsxmake` в `build/rider/xmake/`. Команды Build, Rebuild и Clean вызывают Xmake с окружением соответствующего Conan-профиля. Генератор записывает путь к метаданным, а запуск проверяет их наличие. [Xmake vsxmake](https://xmake.io/guide/extensions/ide-integration.html)

Для Bazel выбран проектный экспорт Makefile-проектов в `build/rider/bazel/`. Команды IDE вызывают тот же `scripts/bazel.py`, метаданные Conan и target, что и CLI. Передавайте `--target` для каждой исполняемой цели. Lavender использует окружение запуска IDE и собственный интерфейс генерации. Проектный экспорт использует уже реализованную проверку профиля и даёт стабильные GUID по Bazel labels. [Lavender](https://github.com/tmandry/lavender)

Если в графе хотя бы одной выбранной цели есть интерфейс C++-модуля, генератор передаёт `--experimental_cpp_modules` всем проектам решения. Модель кода каждой цели получает пути к включаемым файлам и макросы из её действий компиляции Bazel.

В обоих генераторах `--dll-dir` добавляет каталог в начало PATH локального отладчика. Параметр можно повторить для нескольких каталогов. Xmake сохраняет остальные переменные запуска цели и значения PATH, сгенерированные `vsxmake`. [Проверка отладки](../qualification/build-qualification.md#отладка-решений)

## Диагностика и ограничения

В Build Console ошибки MSVC и clang-cl содержат файл, строку и код диагностики, когда компилятор их сообщает. Смотрите первый исходный сбой, затем путь к stdout или stderr сборщика. Если стандартные типы доступны компилятору, а редактор их подчёркивает, сверьте профиль, C++ standard и базу компиляции, затем обновите или перезагрузите решение. `ClInclude` — тип элемента MSBuild для заголовка. При отсутствующем generated header сначала проверьте правило, которое создаёт файл, и конфигурацию экспорта.

Предупреждение плагина Xmake о недоступном toolkit для профиля относится к его собственному обновлению `compile_commands.json`. Для решения Almond базу можно создать при экспорте через `--database` и обновлять через сохранённый запрос. При сообщении о Conan metadata проверьте выбранный профиль и пути из `almond build configure`.

Для Lua 5.4 установите объявления DSL командой `almond tools luals`. Если Rider открыл вынесенное решение и LuaLS видит другой корень, укажите абсолютный `<workspace>/.almond/luals` в `Lua.workspace.library` в настройках LuaLS для этого рабочего пространства. [Конфигурация LuaLS](../reference/almond-lua.md#проверка-и-luals)

## Результаты квалификации

Автоматические проверки разбирают оба формата solution и запускают Build, Rebuild и Clean через MSBuild. Ручные прогоны Rider и Visual Studio подтверждают загрузку и действия конкретной версии IDE. Сведения о проверенной версии, среде и прошедших операциях приведены в отчётах. [Матрица сборки и IDE](../qualification/build-qualification.md) · [Квалификация миграции](../development/rust-cli-migration.md)
