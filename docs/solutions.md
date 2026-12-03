# Решения для Rider и Visual Studio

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

В обоих генераторах `--dll-dir` добавляет каталог в начало PATH локального отладчика. Параметр можно повторить для нескольких каталогов. Xmake сохраняет остальные переменные запуска цели и значения PATH, сгенерированные `vsxmake`. [Проверка отладки](build-qualification.md#отладка-решений)

Если IDE сообщает `Missing Conan metadata`, прочитайте ключ конфигурации и каталог в сообщении. Для этой комбинации снова получите `host.profile` и `build.profile`, выполните шаг Conan и перегенерируйте решение. Ошибка воспроизводится при указании отсутствующего `--conan-dir` в обоих генераторах. Для командных настроек используйте отдельные файлы вне каталога генерации.

На Visual Studio 18.12.1 оба решения для MSVC C++20 Debug загрузились через `devenv.com /Build`. Build, Rebuild, Clean и повторный Build прошли через MSBuild. После добавления тестовой цели Bazel генератор сохранил GUID исходной цели и содержимое её `.vcxproj.user`.
