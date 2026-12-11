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

## Экспорт нативного проекта

Зарегистрируйте нативные определения через `almond project adopt` и проверьте профиль в `almond.lua`. Укажите точные имена Xmake или labels Bazel.

```powershell
almond ide generate visual-studio --backend xmake --profile debug --targets app
almond ide generate visual-studio --backend bazel --profile debug --targets //:app
```

Команды проектов используют тот же CLI, профиль и подготовленные зависимости. Для launch с DLL объявите нужные runtime-каталоги в Lua. [Настройки решения и запуска](../reference/almond-lua.md#решение-и-запуск)

## Диагностика и ограничения

В Build Console ошибки MSVC и clang-cl содержат файл, строку и код диагностики, когда компилятор их сообщает. Смотрите первый исходный сбой, затем путь к stdout или stderr сборщика. Если стандартные типы доступны компилятору, а редактор их подчёркивает, сверьте профиль, C++ standard и базу компиляции, затем обновите или перезагрузите решение. `ClInclude` — тип элемента MSBuild для заголовка. При отсутствующем generated header сначала проверьте правило, которое создаёт файл, и конфигурацию экспорта.

Предупреждение плагина Xmake о недоступном toolkit для профиля относится к его собственному обновлению `compile_commands.json`. Для решения Almond базу можно создать при экспорте через `--database` и обновлять через сохранённый запрос. При сообщении о Conan metadata проверьте выбранный профиль и пути из `almond build configure`.

Для Lua 5.4 установите объявления DSL командой `almond tools luals`. Если Rider открыл вынесенное решение и LuaLS видит другой корень, укажите абсолютный `<workspace>/.almond/luals` в `Lua.workspace.library` в настройках LuaLS для этого рабочего пространства. [Конфигурация LuaLS](../reference/almond-lua.md#проверка-и-luals)

## Результаты квалификации

Автоматические проверки разбирают оба формата solution и запускают Build, Rebuild и Clean через MSBuild. Ручные прогоны Rider и Visual Studio подтверждают загрузку и действия конкретной версии IDE. Сведения о проверенной версии, среде и прошедших операциях приведены в отчётах. [Матрица сборки и IDE](../qualification/build-qualification.md)
