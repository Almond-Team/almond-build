# Настройка рабочей копии Almond Build

## Сборка CLI

Установите Rust 1.89 или новее. Из корня рабочей копии выполните в PowerShell.

```powershell
cargo build --release --locked
cargo test --locked
.\target\release\almond.exe --version
```

Исполняемый файл также можно установить через `cargo install --locked --path .`. В manifest Cargo публикация в реестре выключена, готовый бинарник поставляется ZIP-архивом. Исходники CLI находятся в `src/`.

## Окружение Conan

Для Conan нужен Python 3.11 или новее. `tools/setup_dev.py` устанавливает закреплённую версию Conan в `.venv` рабочей копии.

```powershell
python tools/setup_dev.py
$env:ALMOND_CONAN_PATH = (Resolve-Path .\.venv\Scripts\conan.exe).Path
& $env:ALMOND_CONAN_PATH --version
```

В Linux используйте `python3 tools/setup_dev.py` и `./.venv/bin/conan`. Если меняется версия базового интерпретатора, перенесите прежнее окружение и подготовьте новое.

`cargo test --locked` проверяет Rust CLI, включая чтение Lua, установку LuaLS и контракты CLI. Проверки с установленными C++-инструментами запускаются отдельно. [Проверки checkout в CI](../../.github/workflows/rust-cli.yml)

## Расположение ресурсов

- `src/` содержит команды, обработчики Lua и адаптеры backend. Интеграционные тесты Cargo расположены в `tests/`.
- `conan/almond-build/`, `xmake/` и `bazel/` содержат общую интеграцию потребителей с соответствующими инструментами.
- `resources/config/windows-tools.json` содержит версии и контрольные суммы инструментов.
- В `resources/quality/` находятся настройки форматирования и анализа.
- В `resources/templates/` находятся шаблоны, включая `conanfile.py.in`.
- `examples/` содержит самостоятельные примеры. `tests/windows_qualification.rs` запускает Windows-сценарии, а `tests/fixtures/windows-release/` содержит их входные файлы. Сценарии в `tests/qualification/verify_rust_*.py` позволяют вручную проверить отдельные возможности Rust CLI.

## Нативная проверка Windows

Выполните из корня checkout после сборки CLI и установки Conan. Пример использует MSVC C++20 Debug и проверяет сборку, запуск и экспорт solution нативного Xmake-проекта.

```powershell
$env:ALMOND_QUALIFICATION_EXE = (Resolve-Path .\target\release\almond.exe).Path
$setup = ./.github/scripts/prepare-windows-qualification.ps1 `
    -Almond $env:ALMOND_QUALIFICATION_EXE -Conan $env:ALMOND_CONAN_PATH `
    -Directory build/q/environment -Compiler msvc -CppStd 20 -Mode debug -Runtime dynamic
$env:ALMOND_QUALIFICATION_SETUP = Join-Path (Resolve-Path build/q/environment) 'setup.json'
$setup | Set-Content -LiteralPath $env:ALMOND_QUALIFICATION_SETUP -Encoding utf8
$prepared = $setup | ConvertFrom-Json
$env:ALMOND_XMAKE_PATH = $prepared.tools.xmake
$env:ALMOND_QUALIFICATION_MSBUILD = $prepared.msbuild
$env:ALMOND_QUALIFICATION_WORK = 'build/q/native-xmake'
cargo test --locked --test windows_qualification release::native_xmake -- --ignored --exact
```

Для Bazel передайте `-Backends xmake,bazel`, задайте `ALMOND_BAZEL_PATH` из `$prepared.tools.bazel` и запустите `release::native_bazel` с отдельным каталогом отчётов. Для managed-проектов доступны `release::managed_xmake` и `managed_bazel`. Успешный сценарий записывает `contract.json` рядом с журналами команд. [Руководство по Windows](../guides/windows-setup.md) · [Проверенные связки](../qualification/windows-qualification.md)

## Публикация релиза CLI

Пуш тега `v1.0.0-rc.N` запускает сборку, автоматические проверки и публикацию Rust prerelease. Версия тега должна соответствовать `Cargo.toml` в коммите под тегом. Релизный workflow собирает Windows x64 ZIP, проверяет CLI, базовые команды и сквозные сценарии на распакованном архиве и проверяет запуск с объявленным runtime. Затем gate сверяет архив, коммит и обязательные отчёты. Ручные прогоны Rider и Visual Studio дополняют свидетельства RC по желанию. Для стабильного `v1.0.0` действует отдельный порядок с полной матрицей.

Архив содержит `almond.exe`, лицензии и атрибуцию, закреплённые версии инструментов и патчи Bazel. Метаданные выпуска связывают архив с SHA-256 и коммитом. `almond release requirements v1.0.0-rc.2` показывает матрицу, `release describe --artifact <файл> --commit <sha>` формирует описание, а `release verify` сверяет доказательства квалификации. Ячейка `managed-bazel-msvc` запускает Rust-тест `managed_bazel` над CLI из ZIP и сохраняет `contract.json`. [Workflow выпуска](../../.github/workflows/release-rust-cli.yml) · [Справочник release](../reference/cli.md#release)
