# Подготовка Windows x64

Установите Almond Build, Conan 2, Visual Studio с MSVC x64 и Windows SDK. Для профиля `clang-cl` также нужен LLVM с ABI MSVC. При работе из репозитория можно установить закреплённый Conan в локальный `.venv`. [Установка и первый проект](cli.md#установка) · [Настройка рабочей копии](../development/setup.md)

## Выбор инструментов и профиля

Из каталога проекта выполните команды для профиля, объявленного в `almond.lua`.

```powershell
almond env doctor --profile debug
almond env setup --backend xmake --profile debug
almond build configure --backend xmake --profile debug
```

`env doctor` показывает найденные пути и версии. `env setup` проверяет инструментарий и при необходимости подготавливает закреплённый сборщик. `build configure` разрешает зависимости и записывает отдельные Conan host/build-профили. Host-профиль использует компилятор, архитектуру, C++ standard, режим и CRT целевой конфигурации. Build-профиль описывает инструменты, запускаемые на машине сборки.

Для Bazel передайте `--backend bazel`. Явные параметры `--conan-path`, `--xmake-path`, `--bazel-path`, `--clang-cl-path` и `--vs-root` выбирают установку. `--offline` ограничивает подготовку доступными локально средствами. Сохранить пути для рабочей копии можно в `almond.local.toml`. [Приоритет настроек](../reference/almond-lua.md#инструменты-и-локальные-настройки)

## Проверки рабочей копии

Инструментарий Windows CI выбирается по закреплённым версиям из `resources/config/windows-tools.json`. Для каждой ячейки Rust CLI подготавливает собственное рабочее состояние. Отчёт подготовки содержит профиль, пути к инструментам и MSBuild. Сквозные сценарии выполняйте на копиях примеров с отдельными каталогами отчётов. [Запуск из checkout](../development/setup.md#нативная-проверка-windows) · [Матрица Windows](../qualification/windows-qualification.md)
