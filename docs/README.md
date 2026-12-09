# Документация Almond Build

## Навигация

Начните с руководства для своей задачи. Справочники описывают команды и поля конфигурации, а отчёты фиксируют результаты для конкретных проверенных сочетаний инструментов и платформ.

## Руководства

| Задача | Документы |
| --- | --- |
| Установить CLI и начать сборку | [Команда `almond`](guides/cli.md) · [Подготовка Windows](guides/windows-setup.md) |
| Описать цели или подключить существующий проект | [Управляемый проект](guides/managed-project.md) · [`project adopt`](guides/cli-adopt.md) |
| Настроить поставку зависимостей | [Lock, Conan Editable и submodules](guides/conan-delivery.md) · [Xmake](guides/conan-xmake.md) · [Bazel](guides/conan-bazel.md) |
| Работать в IDE | [Решения Rider и Visual Studio](guides/solutions.md) |
| Проверить код | [Диагностика Windows](guides/windows-diagnostics.md) · [Санитайзеры и покрытие](guides/instrumentation.md) |
| Измерить и улучшить производительность | [Бенчмарки](guides/benchmarking.md) · [Профилирование](guides/profiling.md) · [Инструменты компиляции](guides/compiler-tools.md) · [LTO, PGO и SIMD](guides/optimization.md) |
| Подключить численные библиотеки | [BLAS и LAPACK](guides/cpu-numerical-backends.md) · [Дополнительные библиотеки](guides/numerical-addons.md) |

## Справочник

- [Полный синтаксис команд и флагов `almond`](reference/cli.md)
- [Полная схема `almond.lua`, настройки инструментов и расположение артефактов](reference/almond-lua.md)
- [Справочник совместимости `almond.toml` и переход на Lua](reference/almond-toml.md)
- [Реестр зависимостей](reference/dependencies.md)
- [Лицензирование проекта, зависимостей и CodeQL CLI](reference/licensing.md)

## Разработка

- [Cargo, локальная среда Conan, тесты и выпуск Rust CLI](development/setup.md)
- [Переход с прежнего CLI и результаты миграции](development/rust-cli-migration.md)
- [Воспроизведение квалификации в Debian под QEMU](development/debian-qualification.md)
- [Дорожная карта](development/implementation-roadmap.md)

## Результаты квалификации

- [CLI](qualification/cli-qualification.md) и [управляемые проекты](qualification/managed-project-qualification.md)
- [Матрица сборки и решений IDE](qualification/build-qualification.md) и [конфигурации Windows](qualification/windows-qualification.md)
- [Граф Conan и ABI](qualification/conan-qualification.md)
- [Тесты, анализ и документация C++ API](qualification/cpp-qualification.md)
- [Vulkan, Slang и GPU-провайдеры](qualification/gpu-qualification.md)
- [Релиз Windows, DLL, PDB и SBOM](qualification/release-qualification.md)
- [Открытые проверки](qualification/open-qualification.md)
