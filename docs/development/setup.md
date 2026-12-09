# Настройка рабочей копии Almond Build

## Сборка CLI

Установите Rust 1.89 или новее. Из корня рабочей копии выполните в PowerShell.

```powershell
cargo build --release --locked
cargo test --locked
.\target\release\almond.exe --version
```

Исполняемый файл также можно установить через `cargo install --locked --path .`. В manifest Cargo публикация в реестре выключена, готовый бинарник поставляется ZIP-архивом. Исходники CLI находятся в `crates/almond-cli/`. [Rust и Lua](rust-cli-migration.md)

## Окружение Conan и модульные тесты

Python 3.11 или новее используется для Conan и сценариев квалификации. `tools/setup_dev.py` устанавливает версию Conan из манифеста инструментов в `.venv` рабочей копии.

```powershell
python tools/setup_dev.py
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$env:PATH = "$(Split-Path $python);$env:PATH"
$env:PYTHONPATH = (Resolve-Path ./src).Path
& $python -B -m unittest discover -s tests/unit -p 'test_*.py'
conan --version
```

В Linux используйте `python3 tools/setup_dev.py` и `./.venv/bin/python`. Если меняется версия базового интерпретатора, перенесите прежнее окружение и подготовьте новое. Поддерживающие модули лежат в `src/almond_build/`, а точки входа квалификации находятся в `tools/`, `scripts/` и `tests/qualification/`.

`cargo test --locked` проверяет Rust CLI, включая чтение Lua, установку LuaLS и контракты CLI. Из корня checkout `almond qualify list` и `almond qualify show <сценарий>` показывают доступные прогоны. Современные сквозные проверки находятся в `tests/qualification/verify_rust_*.py`. Передайте собственный `--work` под `build/` и пути к `almond.exe`, Conan, backend и MSBuild согласно справке сценария. [Проверки checkout в CI](../../.github/workflows/rust-cli.yml)

## Расположение ресурсов

- `crates/almond-cli/` содержит команды, обработчики Lua, адаптеры backend и тесты CLI.
- `conan/almond-build/`, `xmake/` и `bazel/` содержат общую интеграцию потребителей с соответствующими инструментами.
- `resources/config/windows-tools.json` содержит версии и контрольные суммы инструментов.
- `resources/config/benchmark-report-requirements.txt` закрепляет зависимости HTML-отчётов.
- В `resources/quality/` находятся настройки форматирования и анализа.
- В `resources/templates/` находятся шаблоны, включая `conanfile.py.in`.
- `examples/qualification/` содержит исходники самостоятельных примеров. `tests/qualification/` содержит сценарии, которые их собирают и проверяют.

## Нативная проверка Windows

Выполните из корня checkout в PowerShell. Шаги подготавливают MSVC C++20 Debug, показывают оба Conan-профиля и проверяют компиляцию, линковку и запуск небольшого C++-примера.

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$tools = & ./scripts/bootstrap.ps1 -Python $python | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Windows environment preparation failed' }
$prepared = & $python -B tools/doctor.py --toolchain-only --write-profiles --compiler msvc --cppstd 20 --mode debug | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Conan profile generation failed' }
& $tools.tools.conan.path profile show -pr:h $prepared.profiles.host -pr:b $prepared.profiles.build
if ($LASTEXITCODE) { throw 'Conan profile inspection failed' }
& $python -B tests/qualification/verify_windows.py --compiler msvc --cppstd 20 --mode debug
if ($LASTEXITCODE) { throw 'Windows compiler probe failed' }
```

Для другого компилятора, SDK или режима передайте явные параметры. [Руководство по Windows](../guides/windows-setup.md) · [Проверенные связки](../qualification/windows-qualification.md)

## Публикация релиза CLI

Пуш тега `v1.0.0-rc.N` запускает сборку, автоматические проверки и публикацию Rust prerelease. Версия тега должна соответствовать `Cargo.toml` в коммите под тегом. Релизный workflow собирает Windows x64 ZIP, проверяет CLI, базовые команды и сквозные сценарии на распакованном архиве и проверяет запуск с объявленным runtime. Затем gate сверяет архив, коммит и обязательные отчёты. Ручные прогоны Rider и Visual Studio дополняют свидетельства RC по желанию. Для стабильного `v1.0.0` действует отдельный порядок с полной матрицей.

Архив содержит `almond.exe`, лицензии и атрибуцию, закреплённые версии инструментов и патчи Bazel. Метаданные выпуска связывают архив с SHA-256 и коммитом. Локально `almond release requirements v1.0.0-rc.1` показывает матрицу, `release describe --artifact <файл> --commit <sha>` формирует описание, а `release verify` сверяет доказательства квалификации. [Workflow выпуска](../../.github/workflows/release-rust-cli.yml) · [Проверки RC](rust-cli-migration.md#релизная-проверка) · [Справочник release](../reference/cli.md#release)
