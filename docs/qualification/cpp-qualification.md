# Тесты и проверки C++ на Windows

Квалификационный пример проверяет вычисление проекции на отрезок. Публичный заголовок и именованный модуль используют один вычислительный контракт. Xmake и Bazel запускают один набор GoogleTest и GoogleMock из общего Conan-графа с Eigen. [Исходники примера](../../examples/qualification/testing/API.md) · [Подготовка Windows](../guides/windows-setup.md)

## Сборка и тесты

Запускайте команды из корня репозитория с Python из окружения Conan. Выберите новый короткий каталог под `build/q/` для каждого прогона.

```powershell
$python = (Get-Command python.exe).Source
$profile = & $python -B scripts/doctor.py --toolchain-only --write-profiles `
    --compiler clang-cl --cppstd 20 --mode debug | ConvertFrom-Json
& $python -B tests/qualification/verify_testing.py --work build/q/cpp20 `
    --profile-dir $profile.profiles.directory --analyze
```

Повторите запуск с `--cppstd 23` или `--compiler msvc` и другим путём `--work`. `--analyze` использует clang-cl и clang-tidy из одной установки LLVM. Флаг `--prove-regression` временно убирает нормировку в копии исходников и проверяет, что фиксированный регрессионный тест падает. После восстановления источника примеры снова собираются и запускаются.

Conan использует [lock-файл тестового графа](../../examples/qualification/testing/conan.lock). Для сборки GoogleTest под clang-cl CMake использует готовый Ninja из выбранной установки Visual Studio или из `PATH`. При наличии нужных пакетов укажите `--conan-home <путь> --offline` для повторного запуска с тем же кешем. Сборщику Bazel также нужен подготовленный кеш его модулей.

В `report/` сохраняются `xmake.xml`, `bazel.xml`, `testing.json`, Conan-граф и журналы. Оба сборщика компилируют положительные `static_assert`, импортируют именованный модуль и отдельно проверяют отказ для специализации на четырёх координатах. Неожиданная успешная компиляция этой цели завершает проверку ошибкой.

При `--analyze` команда сохраняет базы `compile_commands.json` в `report/xmake-db/` и `report/bazel-db/`. Для Bazel экспорт разворачивает response-файлы и module map из действий `CppCompile` выбранной цели. Он опускает параметры записи файла зависимостей `.d`, чтобы анализ не менял выходы сборки. Для повторного анализа сохраните рабочие каталоги и PCM, на которые ссылаются команды. clang-tidy проверяет файл с Eigen и импортёр модуля. Блокирующие правила заданы в `WarningsAsErrors`, остальные включённые диагностики сохраняются в журналах.

## Подготовка утилит

Утилиты качества готовятся по запросу. Закреплённые версии Doxygen, Buildifier, StyLua и Ruff доступны из проверенной установки или из локального кеша `build/tools/`. При отсутствии подходящего бинарника команда скачивает официальный релиз для Windows x64, проверяет SHA-256 и сохраняет его в каталоге версии. Для Doxygen вместе с бинарником готовится `libclang.dll` из того же архива. Флаг `--offline` использует подготовленные файлы и подходящие системные установки. [Расположение манифеста инструментов](../development/setup.md#расположение-ресурсов)

```powershell
& $python -B scripts/quality.py prepare
```

Явный путь задаётся через `--tool ИМЯ=ПУТЬ`. clang-format и clang-tidy берутся из закреплённого LLVM. Обычная подготовка Xmake, Bazel и Conan доступна как самостоятельная команда. [Реестр зависимостей](../reference/dependencies.md)

## Форматирование, линтеры и API

```powershell
& $python -B scripts/quality.py format --work build/q/fmt --probe
& $python -B scripts/quality.py lint   --work build/q/lint --offline --probe
& $python -B scripts/quality.py docs   --work build/q/docs --offline --probe
```

`format` проверяет C++-исходники и интерфейс модуля тестового примера без записи. Для применения форматирования запустите `format` с `--fix` вместо `--probe`. `lint` направляет Starlark и Lua примера и общих тестовых правил в Buildifier и StyLua, а активные Python-скрипты подготовки, проверки и рецепт примера в Ruff.

`docs` создаёт `api/html/index.html` и XML. Проверка находит публичный шаблон из заголовка, именованный модуль и его экспортируемый шаблон, затем сверяет ссылки со входной страницы. `--probe` проверяет, что утилиты отклоняют повреждённые копии входных файлов, в том числе устаревшую API-ссылку. CI сохраняет диагностику каждого запуска и публикует API-документацию после успешной проверки. [Windows CI](../../.github/workflows/windows-quality.yml)
