# Квалификация streamline-rust-lua-repository

## Локальные проверки

Проверки выполнены на Windows x64 с Rust 1.89.0 и 1.100.0. Сборка C++ использовала MSVC 14.52.37025, Windows SDK 10.0.26100.0, Xmake 3.1.2, Bazel 9.2.0 и Conan 2.34.0. Отдельная подготовка LLVM подтвердила профиль clang-cl 23.1.0.

| Проверка | Результат |
| --- | --- |
| Rust | 15 модульных и 16 интеграционных тестов плюс отдельный `backend_adapter`. Rustfmt и Clippy с `-D warnings` прошли. |
| Cargo | `cargo package --locked --offline --allow-dirty` проверил локальный архив. CLI установлен из распакованного `.crate` во временном каталоге за пределами checkout. Проверены версия, справка, Lua scaffold, чтение Lua, лицензии и патчи. |
| Managed Xmake и Bazel | Debug и Release, Conan, база компиляции, `.sln` и `.slnx`, Build/Rebuild/Clean в MSBuild. Артефакты `build/rqmx3/contract.json` и `build/rqb/contract.json`. |
| Native Xmake и Bazel | Debug и Release, точные цели, системная библиотека и Conan, оба формата solution и действия MSBuild. Артефакты `build/rqnx/contract.json` и `build/rqnb/contract.json`. |
| Пакетный цикл | Проверка отсутствующих бинарников, сборка утверждённых ID, архив и два независимых импорта. Артефакты `build/rqp1/availability.json`, `build/rqp2b/binaries.json` и `build/rqp3d/contract.json`. |
| Editable | Две отдельные копии, Debug и Release, отрицательная проверка отсутствующего архива, изменённый результат и возврат к готовому пакету с тем же lock. Артефакт `build/rqef/contract.json`. |
| Conan-поставка | Managed Xmake, native Xmake и managed Bazel выполнили create, bundle и replay. Managed Xmake также проверен внешним CMake-потребителем. Артефакт `build/rqreleasepkg2/contract.json`. |
| C++ и качество | GoogleTest на обоих сборщиках, отрицательная компиляция, намеренно упавший JUnit, форматирование, линт и Doxygen XML. Артефакты `build/rqcpp4/` и `build/rqq/`. |
| Бенчмарки и санитайзеры | Google Benchmark на обоих сборщиках, MSVC ASan с положительным и отрицательным запуском и проверкой границ Conan. Артефакты `build/rqbs2/contract.json` и `build/rqasan/contract.json`. |
| Перенесённые примеры | Нативная цель Bazel `//:importer` с двумя патчами, которые совпадают с исходными Git blobs. Xmake `compile_probe` использовал новое относительное включение правила. Артефакты `build/rqm2/contract.json` и `build/rqct/contract.json`. |
| Исходники и справка | Восемь основных OpenSpec specs и активный change прошли строгую валидацию. Проверены 240 локальных ссылок в изменённых документах. Graphify переиндексировал Rust и 38 документов. |

## GitHub Actions

Ветка `codex/qualify-rc/streamline-rust-lua/1.0.0-rc.2` запускалась без тега. Коммиты `23be6c1` и `ba46ad4` используют версию Cargo `1.0.0-rc.2`.

| Проверка | Свидетельство |
| --- | --- |
| Rust MSRV и stable | Обе ячейки прошли на исправленном коммите. [Rust CLI](https://github.com/Almond-Team/almond-build/actions/runs/48688273894) |
| Режимы санитайзеров и coverage | Шесть ячеек прошли на первом кандидате. [Windows instrumentation](https://github.com/Almond-Team/almond-build/actions/runs/48686276367) |
| Бенчмарки | Обе цели прошли smoke в задании Xmake/Bazel. [Windows benchmark smoke](https://github.com/Almond-Team/almond-build/actions/runs/48686281226) |
| Опциональные фреймворки | Ячейки base, Catch2 и snitch прошли. [Windows optional tests](https://github.com/Almond-Team/almond-build/actions/runs/48686286134) |
| Пакетная матрица | Последний прогон с правилами LF для перенесённых рецептов. [Windows qualification](https://github.com/Almond-Team/almond-build/actions/runs/48688334227) |
| Тесты и качество C++ | Последний прогон с clang-tidy на переносимой единице трансляции из базы сборки. [Windows tests and quality](https://github.com/Almond-Team/almond-build/actions/runs/48688338017) |
| Квалификация ZIP | Сборка архива и проверка чистого runtime прошли. [Windows x64 archive](https://github.com/Almond-Team/almond-build/actions/runs/48688274873) |

В первом прогоне Conan отказался разрешать закреплённые пакеты, потому что Windows checkout менял байты перенесённых исходников. Исправленные правила `.gitattributes` проверены отдельным checkout с `autocrlf=true`. В нём получены те же три RREV, которые ожидает текущий lock.

Clang-tidy анализирует переносимую единицу трансляции из базы каждого сборщика. При анализе базы Bazel CLI исключает параметры записи depfile из временной копии. Исходная база осталась побайтно прежней. Артефакт повторной локальной проверки `build/rqclangq2/analysis-retry.json`.

ZIP-кандидат `ba46ad42c314cc35523c75c89c591de6f7f48f91` сохранён в `build/streamline-rust-lua/hosted-ba46ad4/almond-windows-x64.zip`. SHA-256 архива `b961a3cb6bec6b4d5bfc67c5de092f64e78a8af3445a2a96888c137379289ea3`. В ZIP сверены бинарник, Cargo.lock, лицензии, происхождение и два канонических патча. Отчёт GitHub подтверждает MSRV, stable, запуск распакованного EXE и Cargo-установку из пакета этого коммита.

Контейнер Windows Server 2025 Datacenter 26100.34034 на образе раннера 20261207.335.1 подтвердил код `0xC0000135` до установки runtime. После установки подписанного Visual C++ Redistributable 14.52.37025.0 выполнил `--version`, Lua scaffold и `project info`. Отчёт `build/streamline-rust-lua/hosted-ba46ad4/runtime/runtime-contract.json` связан с архивом по SHA-256. [Задание чистого runtime](https://github.com/Almond-Team/almond-build/actions/runs/48688274873/job/149660264468)

Сохранённая ревизия `almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248` содержит историческую подсказку для ручного запуска Conan с неполным host-профилем. CLI и CI подготавливают профиль через Rust. Правка в байтах рецепта потребовала бы смены Conan-ревизии и закреплений потребителей.
