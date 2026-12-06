# Настройка рабочей копии Almond Build

## Введение

Подготовьте checkout, чтобы запускать локальные изменения CLI, проверить их модульными тестами и собрать устанавливаемый пакет.

## Окружение и модульные тесты

Выберите Python 3.11 или новее. Для повседневной разработки используйте Python 3.12, как в квалификационном CI. Из корня рабочей копии выполните в PowerShell.

```powershell
python tools/setup_dev.py
.\.venv\Scripts\python.exe -m almond_build.cli --version
.\.venv\Scripts\python.exe -B -m unittest discover -s tests/unit -p 'test_*.py'
```

В Linux используйте `python3 tools/setup_dev.py` и `./.venv/bin/python` для последующих команд. При запуске из другого каталога передайте полный путь к скрипту. Он создаст `.venv` рядом с `pyproject.toml`, установит проект в editable-режиме и проверит установку с помощью `pip check` и запуска CLI.

Повторите команду после изменения деклараций зависимостей или после сбоя установки. При смене версии Python перенесите прежнюю `.venv` в отдельный каталог и запустите подготовку выбранным интерпретатором. Чтобы обращаться к `almond` по имени, активируйте окружение в текущей оболочке или добавьте его каталог скриптов в PATH этого сеанса.

Для нативной сборки подготовьте выбранный backend командой `almond env setup` из рабочей копии проекта-потребителя. Сценарии квалификации доступны из checkout Almond Build через `almond qualify list` и `almond qualify show <сценарий>`. [Подготовка Windows](../guides/windows-setup.md) · [Руководство по CLI](../guides/cli.md)

## Структура репозитория

Исходники пакета находятся в `src/almond_build/`. Модуль `cli.py` регистрирует обработчики из `commands/`. Модель и операции проекта находятся в `project/`, а работа с компиляторами, Conan и сборщиками — в `integrations/`.

Команды сопровождения checkout находятся в `tools/`. Например, подготовка профилей запускается через `python -B tools/doctor.py`, проверка исходников — через `python -B tools/quality.py`. Точки входа в `scripts/` обеспечивают совместимость существующих вызовов и ранее созданных решений.

## Расположение ресурсов

В рабочей копии эти файлы лежат под `resources/`. После установки wheel они доступны под `share/almond-build/` в каталоге окружения Python.

- `config/windows-tools.json` содержит версии и контрольные суммы инструментов.
- `config/benchmark-report-requirements.txt` закрепляет зависимости HTML-отчётов.
- В `quality/` находятся настройки форматирования и анализа.
- В `templates/` находятся шаблоны, включая `conanfile.py.in`.

## Локальная сборка wheel

Выполните из корня репозитория в PowerShell. Версия wheel берётся из `pyproject.toml`. Установка проверяет собранный пакет в отдельном окружении.

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$version = & $python -c 'import tomllib; print(tomllib.loads(open("pyproject.toml", encoding="utf-8").read())["project"]["version"])'
if ($LASTEXITCODE) { throw 'Reading the project version failed' }
& $python -m pip wheel --no-deps --wheel-dir dist .
if ($LASTEXITCODE) { throw 'Building the wheel failed' }
$wheel = (Resolve-Path ".\dist\almond_build-${version}-py3-none-any.whl").Path

$cliEnv = Join-Path $env:LOCALAPPDATA 'Almond\cli'
& $python -m venv $cliEnv
if ($LASTEXITCODE) { throw 'Creating the CLI environment failed' }
$cliScripts = Join-Path $cliEnv 'Scripts'
& (Join-Path $cliScripts 'python.exe') -m pip install $wheel
if ($LASTEXITCODE) { throw 'Installing the wheel failed' }
& (Join-Path $cliScripts 'almond.exe') --version
```

`--no-deps` собирает wheel Almond Build. При установке `pip` разрешает закреплённые версии Conan и TOML Kit и их транзитивные зависимости из настроенного индекса или кеша.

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

Тег `v<версия>` должен указывать на коммит с той же версией в `pyproject.toml` и конфигурацией выпуска. После отправки тега workflow собирает wheel, проверяет его запуск в чистом окружении Windows x64 и прикрепляет к GitHub Release. [Workflow выпуска](../../.github/workflows/release-cli.yml)

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$version = & $python -c 'import tomllib; print(tomllib.loads(open("pyproject.toml", encoding="utf-8").read())["project"]["version"])'
if ($LASTEXITCODE) { throw 'Reading the project version failed' }
git tag -a "v$version" -m "Almond Build $version"
git push origin "v$version"
```

## Ограничения

`tools/setup_dev.py` переиспользует совместимую `.venv`. При смене базового интерпретатора сначала переместите прежнее окружение. Установка зависимостей берёт файлы из настроенного Python-индекса или заполненного кеша. Локальная сборка wheel сама по себе проверяет упаковку Python, а нативные сценарии запускаются отдельно. [Квалификация CLI](../qualification/cli-qualification.md)
