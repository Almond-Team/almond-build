# Almond Build

`almond-build` — общие правила, профили и инструменты сборки C++ для экосистемы Almond. Проект связывает Conan с Xmake и Bazel, чтобы существенные параметры сборки и разрешённые зависимости совпадали в обоих сборщиках и в IDE.

Первый целевой потребитель — Almond Math через Xmake и Conan. Для будущей координации Almond Library предусмотрен Bazel. Текущие реализации проверяются на самостоятельных примерах из `examples/qualification/`. [Матрица сборки и решений](docs/qualification/build-qualification.md) · [Дорожная карта](docs/development/implementation-roadmap.md) · [Открытые проверки](docs/qualification/open-qualification.md)

Для разработки самого Almond Build подготовьте локальное Python-окружение. [Настройка рабочей копии](docs/development/setup.md)

## Быстрый старт с `almond` на Windows x64

Установите `almond-build` из GitHub Releases или из рабочей копии с `pyproject.toml`. Пакет добавляет команду `almond` и устанавливает требуемую версию Conan. Для создания первого проекта понадобятся совместимые MSVC, Windows SDK и LLVM. [Установка и требования](docs/guides/cli.md#установка) · [GitHub Releases](https://github.com/Almond-Team/almond-build/releases)

После установки выполните в PowerShell из каталога, где будет создан проект.

```powershell
almond project init demo --backend xmake --cppstd 20 --kind app
Set-Location .\demo
almond build run
almond test run
almond ide generate rider --solution-dir .
```

`project init` создаёт исходники, управляемый `almond.toml` со `schema = 2`, файлы сборки, правила игнорирования и первый Conan lock. При включённом Bazel появляется `MODULE.bazel.lock`. Для прежнего нативного шаблона используйте `--native`. Флаг `--solution-dir .` помещает `.sln` в корень `demo`. [Примеры для обоих сборщиков, управление зависимостями и IDE](docs/guides/cli.md)

## Как устроена сборка

1. `bootstrap.ps1` подбирает инструменты по [manifest версий](resources/config/windows-tools.json). Совместимые системные установки могут использоваться сразу. Управляемые инструменты хранятся в `build/tools/`. При выборе Bazelisk скачанная им версия Bazel хранится в кеше Bazelisk.
2. `doctor.py` определяет MSVC, clang-cl и Windows SDK. Для выбранной конфигурации он создаёт `host.profile`, `build.profile` и `selection.json`. Host-профиль описывает целевой код, build-профиль — исполняемые инструменты машины сборки.
3. Conan разрешает прямые и транзитивные зависимости в одном host-графе. Рецепт хранит требования и опции, lock-файл фиксирует выбранные версии и ревизии рецептов. Идентификатор бинарного пакета учитывает настройки, которые влияют на ABI и содержимое пакета.
4. Xmake собирает цели из `xmake.lua` с метаданными, подготовленными Conan. Bazel получает зависимости из того же разрешения через Conan BazelDeps и свои правила Bzlmod. Компоненты, видимость заголовков и линковки, публичные макросы и исполнительные зависимости передаются из выбранных рецептов.
5. `almond ide generate` создаёт решение для Rider или Visual Studio со всеми профилями проекта. Действия IDE используют цели, метаданные и выводы активного профиля, как при сборке из CLI.

Поля проекта и инструментов, приоритеты переопределений и пути к артефактам описаны в [справочнике `almond.toml`](docs/reference/almond-toml.md).

В конфигурациях C++20 и C++23 проверены обычные заголовки и именованные модули. Пакет может поставлять исходники интерфейсов `.cppm`, а потребитель получает совместимый IFC или PCM при своей сборке. Подробности экспорта компонентов и модулей приведены в руководствах для [Xmake](docs/guides/conan-xmake.md) и [Bazel](docs/guides/conan-bazel.md).

## Квалификация окружения из исходников

Следующий сценарий запускает нативный пробник из рабочей копии Almond Build. Откройте PowerShell в её корне и выберите Python, в котором доступен Conan. Нативная матрица проверена на Windows 11 x64. [Матрица ОС и SDK](docs/qualification/windows-qualification.md)

```powershell
$python = (Get-Command python.exe).Source
$tools = & ./scripts/bootstrap.ps1 -Python $python | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Windows environment preparation failed' }

$prepared = & $python -B tools/doctor.py --toolchain-only --write-profiles --compiler msvc --cppstd 20 --mode debug | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Conan profile generation failed' }

& $tools.tools.conan.path profile show -pr:h $prepared.profiles.host -pr:b $prepared.profiles.build
if ($LASTEXITCODE) { throw 'Conan profile inspection failed' }

& $python -B tests/qualification/verify_windows.py --compiler msvc --cppstd 20 --mode debug
if ($LASTEXITCODE) { throw 'Windows compiler probe failed' }
```

Этот прогон проверяет компиляцию, линковку и запуск небольшого C++-примера. Затем можно [собрать тестовый Conan-пакет через Xmake](docs/guides/conan-xmake.md), [подключить этот пакет к Bazel](docs/guides/conan-bazel.md) и [открыть сгенерированные решения в Rider или Visual Studio](docs/guides/solutions.md). В руководстве по [подготовке Windows](docs/guides/windows-setup.md) описаны явный выбор инструментов, настройки SDK и запуск с заполненным локальным кешем.

## Структура репозитория

| Каталог | Содержимое |
| --- | --- |
| `resources/` | Версии инструментов и параметры измерений в `config/`, настройки проверок в `quality/`, шаблоны генерации проектов в `templates/`. |
| `conan/` | Профили, настройки и пакет интеграции `almond-build` для `python_requires`. |
| `xmake/`, `bazel/` | Правила сборки и интеграция каждого сборщика. |
| `src/almond_build/` | Устанавливаемый CLI, проектные операции и интеграции. |
| `tools/` | Подготовка рабочей копии, профили и проверки качества. |
| `scripts/` | Автономные точки входа для существующих команд и действий IDE. |
| `examples/qualification/`, `tests/` | Малые потребители, исходники контрольных сценариев и проверки результатов. |
| `.github/workflows/` | Матрица сборки, проверка пакетов и отдельные задания для инструментов качества, покрытия и бенчмарков. |
| `docs/`, `openspec/` | Руководства, результаты квалификации, требования и задачи. |

Артефакты профилей хранятся в `build/conan/`, решения — в `build/rider/`, а журналы проверок — в каталогах, выбранных в соответствующих руководствах. Для несовместимых профилей используются отдельные каталоги. Lock-файлы, которые используются для воспроизводимости, входят в исходное дерево.

## Документация

[Указатель документации](docs/README.md) ведёт к руководствам пользователя, настройке среды разработки, реестру зависимостей и отчётам о проверках.

## Авторство и лицензия

Автор и правообладатель оригинального Almond Build — **Хитров Владислав Витальевич (Almond)**. [Исходный проект](https://github.com/Almond-Team/almond-build)

Лицензия разрешает некоммерческое использование, изменения и распространение с сохранением авторства и ссылки на исходный проект. Для коммерческого использования требуется предварительное письменное разрешение правообладателя. Условия проекта и сторонних компонентов описаны в [LICENSE](LICENSE), [NOTICE](NOTICE) и [руководстве по лицензированию](docs/reference/licensing.md).
