# Потребление Conan-пакета в Bazel

## Введение

Bazel 9.2.0 и `rules_cc` 0.2.25 зафиксированы в manifest и корневом `MODULE.bazel` примера. Корневой проект владеет выбором версии правил. Он подключает расширение, созданное `BazelDeps`, через `use_extension` и добавляет два Conan-репозитория через `use_repo`. [Bazel Central Registry](https://registry.bazel.build/modules/rules_cc/0.2.25/) [Conan BazelDeps](https://docs.conan.io/2/reference/tools/google/bazeldeps.html)

## Пример потребителя

Подготовьте `$python`, `$profile` и готовые пакеты командами из [инструкции Xmake](conan-xmake.md). Затем создайте отдельный корень сборки для выбранного профиля.

```powershell
$source = 'examples/qualification/bazel-consumer'
$stage = (New-Item -ItemType Directory -Force -Path build/q/bazel-consumer).FullName
foreach ($name in 'MODULE.bazel', 'BUILD.bazel', 'main.cpp', 'module_main.cpp') {
    Copy-Item -LiteralPath (Join-Path $source $name) -Destination $stage
}
Get-ChildItem -LiteralPath examples/qualification/builtin-bazel -Filter 'rules_cc-*.patch' -File |
    Copy-Item -Destination $stage
conan install $source @profiles --no-remote -of $stage --lockfile-out "$stage/conan.lock"
conan graph info $source @profiles --no-remote --lockfile "$stage/conan.lock" --format=json `
    --out-file "$stage/graph.json"

& $python -B scripts/bazel.py --workspace $stage --configuration $profile.profiles.selection `
    --conan-dir "$stage/build/conan" --output-user-root build/q/bazel-out -- run --experimental_cpp_modules //:consumer
& $python -B scripts/bazel.py --workspace $stage --configuration $profile.profiles.selection `
    --conan-dir "$stage/build/conan" --output-user-root build/q/bazel-out -- run --experimental_cpp_modules //:module_consumer
```

## Метаданные профиля и компоненты

`bazel.py` выбирает совместимый установленный Bazel или Bazelisk и настраивает целевой компилятор, стандарт и CRT из `selection.json`. До запуска сборщика он сравнивает выбор с `almond-bazel.json`. Build-профиль отдельно передаётся Conan и используется для его инструментов.

Цель `//:consumer` получает компонент `core`. BazelDeps импортирует обе статические библиотеки из кеша Conan, публичный заголовок и `ALMOND_CORE_LEVEL`. Для проверки поставки готовые пакеты можно перенести в чистый `CONAN_HOME` через `conan cache save --no-source` и `conan cache restore`. До вызова Bazel следует экспортировать тот же `python_requires` и повторить установку потребителя с `--no-remote`.

## Именованные модули

Цель `//:module_consumer` импортирует исходный модуль из того же пакета. Корневой `MODULE.bazel` применяет два патча `rules_cc` 0.2.25. Для MSVC адаптер передаёт вывод компилятора и сканера в UTF-8 и включает импортированные IFC из карты модулей в зависимости компиляции. Для clang-cl требуется `clang-scan-deps.exe` из той же установки LLVM. Bazel использует его зависимости заголовков и импортированные PCM, а линковку выполняет инструмент из выбранного профиля. [Отчёт квалификации](../qualification/build-qualification.md)

## Ограничения

Bzlmod и Conan имеют раздельные lock-файлы. Для воспроизведения под другим профилем подготовьте новый каталог, метаданные Conan и отдельный рабочий корень Bazel. Проверка импортированных модулей относится к закреплённому `rules_cc` с указанными патчами. [Модули и компиляторы](../qualification/build-qualification.md#именованные-модули)
