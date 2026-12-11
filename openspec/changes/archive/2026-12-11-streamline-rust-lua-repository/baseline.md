# Исходная проверка

Исходный коммит `22e1410f1865e33ca389f99c32fa028ad939df3c`, Almond `1.0.0-rc.2`, хост `x86_64-pc-windows-msvc`, Rust и Cargo 1.100.0. Карта CI ниже описывает конфигурацию этого коммита.

| Маршрут | Конфигурации и результаты |
| --- | --- |
| Rust CLI | Windows 2025, Rust 1.89.0 и stable, тесты. На stable также форматирование, Clippy и Cargo-пакет. |
| Windows quality | MSVC и clang-cl, Debug, C++20 и C++23. PR исключает MSVC C++23 и clang-cl C++20. Отчёты GoogleTest/JUnit, Doxygen и диагностические журналы. |
| Windows package cells | При теге MSVC C++20 Release dynamic. Полный dispatch перебирает оба компилятора, C++20 и C++23, Debug, Release и ReleaseWithDebugInfo с dynamic CRT. Отдельная необязательная ячейка MSVC C++20 Release static. Результаты availability probe, package IDs и проверки готового и editable потребителя. |
| Windows instrumentation | MSVC C++20 ASan dynamic. Clang-cl C++20 ASan dynamic, UBSan и ASan+UBSan static, coverage dynamic, а также C++23 ASan+UBSan dynamic. Проверки отрицательного примера, области инструментирования пакета и привязки покрытия к бинарнику. |
| Windows optional / benchmarks | Base, Catch2 и snitch. Smoke Google Benchmark на обоих бэкендах. MSVC C++20, ReleaseWithDebugInfo, dynamic CRT. |
| Windows RC ZIP | Managed и native Xmake и native Bazel для MSVC и clang-cl, managed Bazel MSVC, миграция, Conan package clang-cl и чистый runtime. Каждая ячейка даёт `contract.json` и привязанное к архиву и SHA коммита `evidence.json`. |

Общая Windows action закрепляет MSVC 14.52.37025, SDK 10.0.26100.0, clang-cl 23.1.0 и Conan 2.34.0. Python создаёт `host.profile`, `build.profile` и `selection.json`. Проверки поставки используют host/build-профили раздельно, сохраняют выбранное CRT и проверяют `conan.lock` вместе с package IDs. Релиз использует подготовку через Rust для архивного бинарника и отдельный набор доказательств, включая Cargo-установку и smoke запуска.

## Выполнено локально

- `cargo test --locked --offline` с пользовательским Conan воспроизвёл исходный сбой init. Дочерний Conan завершился кодом 101. При повторном прогоне с временно удалёнными из процесса `ALMOND_CONAN_PATH`, `CONAN_HOME` и каталогами Conan из `PATH` прошли 13 модульных, 21 интеграционный тест и `backend_adapter`.
- `almond --version`, корневая справка, `--format json --version` и `--format json release requirements v1.0.0-rc.2` подтвердили версию, исходное дерево команд и обязательные идентификаторы RC.
- `cargo package --locked --offline --list` перечислил 112 входов, включая Rust-код, рецепт Conan, два патча `rules_cc`, шаблоны, настройки и лицензии. Просмотр существующего `.crate` подтвердил те же группы файлов.
- Действующие jobs GitHub Actions и нативные C++-сценарии этой матрицы в исходном локальном прогоне не запускались.
