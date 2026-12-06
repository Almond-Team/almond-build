# Квалификация релизной поставки на Windows x64

## Среда и объём проверки

Тестовый пакет `almond-qual-release/0.1.0` собирается в MSVC C++20 Release с динамическим CRT. DLL использует Eigen 5.0.1 при компиляции и OpenBLAS 0.3.30 при выполнении. Потребитель получает компонент `api`, компилирует опубликованный модуль и сверяет оба входа в API по результату `header=13 module=13`.

## Упаковка и запуск

### Пример упаковки

Выполните из корня репозитория с Python из окружения Conan. Для повторного прогона укажите новый каталог `--work`.

```powershell
python -B tests/qualification/verify_release.py --conan-home build/q/b13/c --work build/q/r17d
```

Для первого аргумента используется кеш с квалифицированными Eigen и OpenBLAS. Он служит источником точных бинарных ревизий для отдельного кеша сборки. Затем скрипт восстанавливает архив в новом Conan-кеше и запускает Xmake с `--build=never`. Журнал сборки показывает импорт `release_fixture.cppm` из установленного пакета. [Подготовка численных пакетов](../guides/cpu-numerical-backends.md) · [Conan cache](https://docs.conan.io/2/reference/commands/cache.html)

### Состав поставки

Каталог `release/` содержит `packages.tgz`, профили, `conan.lock`, каталог `runtime/` и отдельный `symbols.zip`. Архив кеша сохраняет экспортные файлы рецептов. Установленный бинарный пакет предоставляет публичный заголовок, `.cppm`, импортную `.lib`, DLL и руководство потребителя. Проверка поочерёдно удаляет каждую объявленную часть интерфейса из тестовой копии и сверяет диагностику.

`symbols.json` связывает SHA-256 DLL и EXE с SHA-256 соответствующих PDB, GUID и age из CodeView. Проверка сопоставляет эту идентичность с PDB и отклоняет PDB потребителя для релизной DLL.

## Проверка runtime

`runtime.json` содержит PE-импорты и замыкание DLL. В локальном прогоне с `PATH`, ограниченным `System32`, отсутствие `openblas.dll` вызвало диагностику с именем DLL и ошибку загрузчика `0xc0000135`. Из каталога с полным набором DLL тестовый EXE запустился и выдал ожидаемый результат. Профиль требует `vcruntime140.dll` из совместимого Microsoft Visual C++ Redistributable.

## SBOM, лицензии и восстановление

Сценарий выпуска сохраняет CycloneDX 1.6 из разрешённого Conan-графа и Bzlmod lock-файла. В SBOM записаны имя, версия, RREV, package ID и PREV каждого Conan-пакета, а также версии и SHA-256 реестровых дескрипторов Bzlmod. Компоненты Bazel отмечены как зависимости сборки. Файлы runtime имеют отдельные SHA-256. Схема CycloneDX валидируется локально. [Спецификация CycloneDX 1.6](https://cyclonedx.org/docs/1.6/json/)

### Пример проверки и восстановления

```powershell
python -B tests/qualification/verify_release_reports.py --work build/q/report17a --bazel-root build/q/bazel-out generate `
    --qualification build/q/r17d --schema-dir build/tools/cyclonedx/1.6 `
    --schema-python build/tools/sphinx-breathe/8.2.3-4.36.0/Scripts/python.exe `
    --syft build/tools/syft/1.57.2/dist/syft.exe `
    --scancode build/tools/scancode/32.5.0/Scripts/scancode.exe

python -B tests/qualification/verify_release_reports.py --work build/q/replay17 --bazel-root build/q/bazel-out replay `
    --release build/q/r17d/release
```

Понадобятся `jsonschema==4.26.0`, схемы `bom-1.6.schema.json`, `spdx.schema.json` и `jsf-0.82.schema.json` из тега CycloneDX 1.6. Syft 1.57.2 используется из официального Windows ZIP с проверенным SHA-256. ScanCode Toolkit 32.5.0 работает в отдельном Python-окружении с `pluggy==1.6.0`. Сценарий передаёт ScanCode локальный `PATH` с каталогами Windows. [Схемы CycloneDX](https://github.com/CycloneDX/specification/tree/1.6/schema) · [Выпуск Syft](https://github.com/anchore/syft/releases/tag/v1.57.2) · [Выпуск ScanCode](https://pypi.org/project/scancode-toolkit/32.5.0/)

### Результаты аудита

Syft сверил хеши всех девяти файлов рабочего образца поставки. Копия с `runtime/unexpected-probe.txt` дала ровно одно добавление. ScanCode нашёл `MPL-2.0` в материалах Eigen и `BSD-3-Clause` в лицензии OpenBLAS. Полный отчёт сохраняет все обнаруженные выражения по файлам.

`manifest.json` хранит хеши поставки, тексты обоих профилей, конфигурацию, исходные аргументы Conan и происхождение пакетов. Повторный запуск восстановил три точные бинарные ссылки Conan и тот же Bzlmod-граф из 27 модулей. Контрольная подстановка другой PREV отклонена.

## Локальный дамп Crashpad

Квалифицирован отдельный тестовый процесс со сборкой `sentry-crashpad/0.6.5`. Он использует опубликованную DLL, локальную базу Crashpad и отключённые загрузки. Исключение `0xe0421709` дало minidump с GUID и age релизной DLL. CDB восстановил кадр `almond::release_fixture::qualification_crash` из PDB, извлечённого из `symbols.zip`.

`tests/qualification/verify_release_crash.py` принимает `--release` с результатом сборки, `--package` с путём установленного бинарного пакета, `--crashpad-graph` с разрешённым JSON после установки проверенной библиотеки Crashpad, `--cdb` и `--work`. Прямому клиенту на Windows требуется `Advapi32.lib` для вызовов дескрипторов безопасности. [Рецепт Crashpad](https://conan.io/center/recipes/sentry-crashpad)

## Руководство по API

Sphinx 8.2.3 и Breathe 4.36.0 строят руководство 0.1.0 из Doxygen XML тестового API. Проверены ссылки на шаблоны `project_segment` и `module_projection`. Sphinx в строгом режиме отклоняет ссылку на удалённый экспорт.

### Пример генерации Sphinx

```powershell
python -B scripts/quality.py docs --work build/q/api17-doxygen --offline
python -B tests/qualification/verify_release_docs.py --work build/q/api17-sphinx-final sphinx `
    --python build/tools/sphinx-breathe/8.2.3-4.36.0/Scripts/python.exe `
    --doxygen-xml build/q/api17-doxygen/api/xml
```

MrDocs 0.8.0 из выпуска 2026.11.10 обработал тот же API с базами компиляции C++20 и C++23. Clang скомпилировал модуль в обоих режимах. MrDocs вывел шаблон заголовка `project_segment` с параметром `Dimension` и ограничением `ProjectionDimension`. В его выходе отсутствовали имя модуля и экспортированный `module_projection`. Проверка фиксирует поддержку шаблонов заголовка и ограничение для документации именованных модулей. [Использование баз компиляции в MrDocs](https://mrdocs.com/docs/mrdocs/2026.11.10/usage.html)

### Пример запуска MrDocs

```powershell
python -B tests/qualification/verify_release_docs.py --work build/q/api17-mrdocs-proof mrdocs `
    --executable build/tools/mrdocs/2026.11.10/dist/MrDocs-0.8.0-win64/bin/mrdocs.exe
```

## Границы проверки

Для закрытия 17.4 нужен запуск этого каталога на чистой Windows с объявленным CRT. Локальный прогон выполнен на Windows 11 Home Single Language с установленным CRT. Поддерживаемая среда Windows Sandbox на этой редакции отсутствует. [Поддерживаемые редакции Windows Sandbox](https://learn.microsoft.com/en-us/windows/security/threat-protection/windows-sandbox/windows-sandbox-overview) · [Microsoft Visual C++ Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist)

Результаты Doxygen, Sphinx и MrDocs относятся к тестовому API. Для named modules экспорт отдельно проверяется на наличии символа в итоговом руководстве.
