# Almond Build

`almond-build` — общие правила, профили и инструменты сборки C++ для экосистемы Almond. Проект связывает Conan с Xmake и Bazel, чтобы существенные параметры сборки и разрешённые зависимости совпадали в обоих сборщиках и в IDE.

Первый целевой потребитель — Almond Math через Xmake и Conan. Для будущей координации Almond Library предусмотрен Bazel. Текущие реализации проверяются на самостоятельных примерах из `examples/qualification/`. [Матрица сборки и решений](docs/build-qualification.md) · [Дорожная карта](docs/implementation-roadmap.md) · [Открытые проверки](docs/open-qualification.md)

## Быстрый старт с `almond` на Windows x64

Установите `almond-build` из GitHub Releases или из рабочей копии с `pyproject.toml`. Пакет добавляет команду `almond` и устанавливает требуемую версию Conan. Для создания первого проекта понадобятся совместимые MSVC, Windows SDK и LLVM. [Установка и требования](docs/cli.md#установка) · [GitHub Releases](https://github.com/Almond-Team/almond-build/releases)

После установки выполните в PowerShell из каталога, где будет создан проект.

```powershell
almond project init demo --backend xmake --cppstd 20 --kind app
Set-Location .\demo
$tools = almond env setup --backend xmake --json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Almond toolchain setup failed' }
$env:Path = "$(Split-Path -Parent $tools.tools.xmake.path);$env:Path"
almond build run
almond test run
```

`project init` создаёт исходники, конфигурацию, правила игнорирования и первый Conan lock. При выборе `--backend bazel` CLI также создаст `MODULE.bazel.lock`. [Примеры для обоих сборщиков, управление зависимостями и IDE](docs/cli.md)

## Как устроена сборка

1. `bootstrap.ps1` подбирает инструменты по [manifest версий](config/windows-tools.json). Совместимые системные установки могут использоваться сразу. Управляемые инструменты хранятся в `build/tools/`. При выборе Bazelisk скачанная им версия Bazel хранится в кеше Bazelisk.
2. `doctor.py` определяет MSVC, clang-cl и Windows SDK. Для выбранной конфигурации он создаёт `host.profile`, `build.profile` и `selection.json`. Host-профиль описывает целевой код, build-профиль — исполняемые инструменты машины сборки.
3. Conan разрешает прямые и транзитивные зависимости в одном host-графе. Рецепт хранит требования и опции, lock-файл фиксирует выбранные версии и ревизии рецептов. Идентификатор бинарного пакета учитывает настройки, которые влияют на ABI и содержимое пакета.
4. Xmake собирает цели из `xmake.lua` с метаданными, подготовленными Conan. Bazel получает зависимости из того же разрешения через Conan BazelDeps и свои правила Bzlmod. Компоненты, видимость заголовков и линковки, публичные макросы и исполнительные зависимости передаются из выбранных рецептов.
5. Для выбранной конфигурации `scripts/solutions.py` генерирует решение для Rider или Visual Studio. Сборка из решения использует те же профиль, метаданные и цели, что и CLI.

В конфигурациях C++20 и C++23 проверены обычные заголовки и именованные модули. Пакет может поставлять исходники интерфейсов `.cppm`, а потребитель получает совместимый IFC или PCM при своей сборке. Подробности экспорта компонентов и модулей приведены в руководствах для [Xmake](docs/conan-xmake.md) и [Bazel](docs/conan-bazel.md).

## Квалификация окружения из исходников

Следующий сценарий запускает нативный пробник из рабочей копии Almond Build. Откройте PowerShell в её корне и выберите Python, в котором доступен Conan. Нативная матрица проверена на Windows 11 x64. [Матрица ОС и SDK](docs/windows-qualification.md)

```powershell
$python = (Get-Command python.exe).Source
$tools = & ./scripts/bootstrap.ps1 -Python $python | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Windows environment preparation failed' }

$prepared = & $python -B scripts/doctor.py --toolchain-only --write-profiles --compiler msvc --cppstd 20 --mode debug | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Conan profile generation failed' }

& $tools.tools.conan.path profile show -pr:h $prepared.profiles.host -pr:b $prepared.profiles.build
if ($LASTEXITCODE) { throw 'Conan profile inspection failed' }

& $python -B tests/verify_windows.py --compiler msvc --cppstd 20 --mode debug
if ($LASTEXITCODE) { throw 'Windows compiler probe failed' }
```

Этот прогон проверяет компиляцию, линковку и запуск небольшого C++-примера. Затем можно [собрать тестовый Conan-пакет через Xmake](docs/conan-xmake.md), [подключить этот пакет к Bazel](docs/conan-bazel.md) и [открыть сгенерированные решения в Rider или Visual Studio](docs/solutions.md). В руководстве по [подготовке Windows](docs/windows-setup.md) описаны явный выбор инструментов, настройки SDK и запуск с заполненным локальным кешем.

## Структура репозитория

| Каталог | Содержимое |
| --- | --- |
| `config/` | Версии, источники и контрольные суммы управляемых инструментов, настройки тестовых сценариев. |
| `conan/` | Профили, настройки и пакет интеграции `almond-build` для `python_requires`. |
| `xmake/`, `bazel/` | Правила сборки и интеграция каждого сборщика. |
| `scripts/` | Подготовка окружения, профили, запуск Bazel, генерация решений, сценарии диагностики и выпуска. |
| `examples/qualification/`, `tests/` | Малые потребители, исходники контрольных сценариев и проверки результатов. |
| `.github/workflows/` | Матрица сборки, проверка пакетов и отдельные задания для инструментов качества, покрытия и бенчмарков. |
| `docs/`, `openspec/` | Руководства, результаты квалификации, требования и задачи. |

Артефакты профилей хранятся в `build/conan/`, решения — в `build/rider/`, а журналы проверок — в каталогах, выбранных в соответствующих руководствах. Для несовместимых профилей используются отдельные каталоги. Lock-файлы, которые используются для воспроизводимости, входят в исходное дерево.

## Руководства

| Если нужно | Документация |
| --- | --- |
| Установить CLI, создать проект и собрать его | [Руководство по `almond`](docs/cli.md) · [Результаты квалификации CLI](docs/cli-qualification.md) |
| Подключить существующий проект Xmake или Bazel | [Пошаговые примеры `project adopt`](docs/cli-adopt.md) |
| Обновить зависимости или собрать несколько проектов вместе | [Lock-файлы, Conan Editable и Git submodules](docs/conan-delivery.md) · [Контроль графа и ABI](docs/conan-qualification.md) |
| Проверить C++-код и сгенерировать API | [Тесты, статический анализ и Doxygen](docs/cpp-qualification.md) · [Дополнительная диагностика Windows](docs/windows-diagnostics.md) |
| Запустить санитайзеры или покрытие | [Профили Windows и результаты Linux](docs/instrumentation.md) · [Воспроизведение тестов в Debian под QEMU](docs/debian-qualification.md) |
| Измерить производительность | [Бенчмарки и HTML-отчёты](docs/benchmarking.md) · [Профилирование](docs/profiling.md) · [LTO, PGO и SIMD](docs/optimization.md) · [Инструменты компиляции](docs/compiler-tools.md) |
| Подобрать численные библиотеки, SDK или шейдерные инструменты | [Реестр зависимостей](docs/dependencies.md) · [BLAS и LAPACK](docs/cpu-numerical-backends.md) · [Опциональные численные зависимости](docs/numerical-addons.md) · [Vulkan, Slang и GPU-провайдеры](docs/gpu-qualification.md) |
| Подготовить поставку | [Релиз Windows, DLL, PDB и SBOM](docs/release-qualification.md) · [Условия лицензирования и CodeQL](docs/licensing.md) |

## Авторство и лицензия

Автор и правообладатель оригинального Almond Build — **Хитров Владислав Витальевич (Almond)**. [Исходный проект](https://github.com/Almond-Team/almond-build)

Лицензия разрешает некоммерческое использование, изменения и распространение с сохранением авторства и ссылки на исходный проект. Для коммерческого использования требуется предварительное письменное разрешение правообладателя. Условия проекта и сторонних компонентов описаны в [LICENSE](LICENSE), [NOTICE](NOTICE) и [руководстве по лицензированию](docs/licensing.md).
