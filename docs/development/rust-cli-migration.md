# Перенос Almond CLI на Rust и Lua

## Инициализация и совместимость с TOML

`almond project init` создаёт `almond.lua`. Для переходного режима передайте `--manifest-format toml`. Управляемый проект получит схему 2, а `--native` или `project adopt` создаст нативный манифест без поля `schema`. `--also-backend` добавляет сборщик управляемому проекту. Повторный запуск сохраняет режим, формат, стандарт и имя. Для явного перехода между форматами используется `project migrate preview|apply|rollback`.

Если Conan и выбранные сборщики доступны, `init` и `adopt` подготавливают lock-файлы. В чистой среде команда может создать проект с `prepared: false`. `--scaffold-only` позволяет отложить подготовку явно. При повторном запуске после установки инструментов Almond продолжает подготовку. Проверки с MSVC и Xmake прошли для управляемого и нативного TOML с C++23, включая lock, Run и экспорт `.slnx`.

Существующие TOML-манифесты используют общий Rust-маршрут Build и IDE. Проверка копии Almond Math сохранила эффективные параметры пяти профилей после преобразования в Lua. Откат восстановил исходный TOML побайтно. Обе версии CLI получили C1083 для отсутствующего в копии `almond/math/core/arithmetic.hpp`.

## Обновление managed-проекта и Conan lock

`almond project generate --check` читает действующие входы и инвентарь файлов без запуска сборщика и без записи. Передайте `--backend`, `--profile` и `--option NAME=VALUE`, чтобы проверить конкретную подготовку. `almond project generate --offline` подготавливает те же данные, что и следующая сборка или генерация solution. Для нового проекта Almond создаёт Conan lock. Последующие операции используют его при подготовке и обновляют сгенерированные файлы после проверки сборщиком. Bazel дополнительно сверяет Bzlmod lock и содержимое файлов, переносимых в промежуточный workspace.

`deps lock create` создаёт первый Conan lock для объявленных профилей. `deps lock check` проверяет покрытие существующего lock и оставляет его байты прежними. Если требуется изменение закреплений, `deps lock preview` показывает кандидат для явного `apply`.

При `ALMOND-CONAN-LOCK-STALE` просмотрите замену lock, затем примените выбранный кандидат. Отчёт показывает добавленные и удалённые ссылки вместе с контекстом Conan. При ручной правке подготовленного файла верните содержимое из последней успешной генерации либо переместите изменённый файл, чтобы Almond мог создать его заново. После прерывания записи следующая операция продолжает публикацию из журнала, если рабочие файлы ещё соответствуют журналу.

```powershell
almond deps lock preview --offline
almond deps lock apply <id>
almond deps add "fmt/11.2.0" --bind "core=fmt:public" --option "header_only=True" --offline
almond deps update fmt --offline
almond deps remove fmt --offline
```

`deps add`, `remove` и `update` создают кандидаты для того же `deps lock apply`. Если проект объявил `dependencyfile "almond-deps.toml"`, изменение декларации сохраняет остальную часть TOML и применяется вместе с lock. Для требований, вычисляемых Lua, CLI возвращает фрагмент для правки `almond.lua`. Для нативного Conan-овнера результат указывает `conanfile.py`. При изменении входов между preview и apply кандидат отклоняется. Указанная версия или диапазон остаётся правилом выбора при `deps update`; lock хранит результат выбора для всех объявленных профилей.

Для локального Conan-рецепта `almond deps vendor add vendor/example --bind core=root --offline` с подключённым файлом зависимостей создаёт кандидат декларации, vendor-каталога и lock. `almond deps vendor update example --from vendor/replacement --offline` предлагает новый закреплённый рецепт и сохраняет существующую привязку компонента. `deps lock apply` проверяет содержимое дерева источника.

`deps editable add <git-url> --conan-ref library/1.0 --bind core=root` подготавливает подмодуль в Git и возвращает кандидат для декларации Conan. После `deps lock apply <id>` команда `deps editable enable library` включает сборку из checkout. `deps editable update library --commit <sha> --preview` проверяет новый рецепт в отдельной копии и показывает изменение gitlink и Conan lock. Примените кандидат через `deps lock apply <id>` или запустите обновление без `--preview` для непосредственного применения. `deps editable sync` возвращает чистый checkout к закреплённой ревизии. `status` сообщает о текущей регистрации, `disable` снимает её. Локальный прогон проверил добавление, повторное применение, синхронизацию, смену gitlink и сохранение активной регистрации.

`deps sync` готовит backend по действующему lock. `deps why` возвращает путь от workspace к пакету, компоненту или системной библиотеке. В графе Conan сохраняются контекст host/build и признаки использования заголовков, библиотек и runtime. Для зарегистрированного editable отчёт указывает относительный путь к исходникам и ревизию, закреплённую в Git.

`almond deps bzlmod check` проверяет действующий `MODULE.bazel.lock`. `almond deps bzlmod preview` разрешает модули в отдельной копии и показывает изменения контрольных сумм реестра. `almond deps bzlmod apply <id>` применяет кандидат, если модульные входы и исходный lock совпадают с просмотренными.

## Нативные цели Bazel и наблюдение за solution

`almond ide generate visual-studio --backend bazel --targets //:probe` выбирает нативную цель по точной метке. Один настроенный запрос возвращает граф целей для профиля. Второй пакетный запрос получает заголовки и параметры компиляции из `CcInfo`. Xmake возвращает свои метаданные одним запросом на профиль. В прогоне `verify_rust_migration.py` запрос `name=c-probe` выбрал цель `//consumers:c-probe` и включил библиотеку `math` из другого пакета. `deps why ws2_32 --backend bazel` показывает системные библиотеки из `linkopts`. В отчёте Conan видны пакеты и их контексты. Для произвольных внешних репозиториев связь с Conan-компонентом требует явной декларации.

Для нативного Bazel с MSVC и C++23 modules доступны патчи `rules_cc` из `toolchain/bazel` архива. Подключите соответствующий патч в `MODULE.bazel` и включите настройку modules в `.bazelrc`. С пропатченным тулчейном Rust-драйвер передаёт MSVC исходные аргументы, переводит диагностику в UTF-8 и сообщает Bazel пути IFC. Проверка `//:importer` прошла с MSVC и без Python в PATH.

`almond ide watch --request <id> --format ndjson` использует параметры сохранённого экспорта. Он объединяет сигналы файловой системы, сравнивает вычисленную конфигурацию и состав файлов и обновляет solution и настроенную базу компиляции. При ошибке редактирования остаётся последняя успешная версия. Остановите наблюдение через Ctrl+C. Перезагрузка открытого solution зависит от IDE. На Windows сигнал от каталога инициирует пересканирование входов, поэтому обновление сохраняет результат при объединении нескольких файловых событий системой.

## Тесты, бенчмарки и расширения Lua

Цели `kind "test"` и `kind "benchmark"` собираются и запускаются из `almond test run` и `almond perf bench run`. `--filter` выбирает цели, `--profile` выбирает их эффективную конфигурацию. Если у цели один именованный запуск, команды берут его окружение, каталог и аргументы. `resources`, `natvis`, `winresources` и `generatedfiles` объявляют материалы цели. `winresources` запускает ресурсный компилятор Xmake, а `generatedfiles` выводит объявленные пути в IDE. Для компиляции сгенерированных файлов подключите правило, которое их создаёт.

```lua
project "math-tests"
    kind "test"
    files { "tests/*.cpp" }
    pch { header = "include/pch.hpp", exclude = { "tests/*-isolated.cpp" } }
    winresources { "tests/version.rc" }
    natvis { "debug/math.natvis" }

extension("codegen", {
    backend = "xmake",
    path = "extensions/codegen.lua",
    symbol = "example.codegen",
    targets = { "math-tests" },
    inputs = { "extensions/*.in" },
    outputs = { "generated.cpp" },
})
```

Для Xmake расширение добавляет именованное правило и объявленные выходы к цели. Для Bazel `extension` подключает макрос и принимает метки в `sources` и `resources`. Дополнительные модули Bzlmod задаются в workspace, например `bazelmodules { zlib = "1.3.1" }`. Для Conan `stage = "generate"` запускает Python-хук внутри Conan и проверяет объявленные выходы. `stage = "package"` добавляет объявленные выходы в `res/almond/<имя расширения>` при `package create`. PCH и компиляция `.rc` через managed Bazel требуют нативного правила либо условия профиля, которое исключает эту настройку для Bazel.

Подготовленный `xmake.lua` проверяет свой инвентарь при прямом запуске Xmake через сохранённый путь к Almond. После изменения входов он сообщает `ALMOND-MANAGED-STALE`. Следующая нормальная сборка Almond обновляет входы, после чего прямой вызов снова проходит.

## Качество и диагностика

`quality format [--fix]`, `quality lint`, `quality analyze` и `quality docs` используют закреплённые версии внешних инструментов. Для clang-tidy можно передать `--database` с именем файла или выбрать `--profile` и `--target` для актуального экспорта. `qualitysettings { clang_tidy_config = "config/clang-tidy.yaml" }` задаёт файл в Lua. При миграции значения переносятся из `[quality]`. Локальная таблица `[quality]` в `almond.local.toml` имеет приоритет над workspace. `inspect binary` и `inspect symbols` сохраняют отчёты LLVM в журналах, а `tool list` показывает версии из манифеста инструментов.

`compile trace` готовит отдельную конфигурацию. Для clang-cl результат включает JSON time trace из Xmake или Bazel. Для MSVC Build Insights команда сохраняет исходный ETL и Chrome Trace JSON. `compile shaders --source compute.slang` компилирует точку входа через Slang и проверяет SPIR-V с `spirv-val`. Для HLSL используется DXC. `--target` выбирает нативную цель backend. Результат компиляции шейдера публикуется после валидации.

`test sanitize` собирает отдельную конфигурацию с выбранным инструментированием. На Windows проверены MSVC AddressSanitizer и clang-cl AddressSanitizer и UndefinedBehaviorSanitizer с release CRT. `test coverage run` запускает инструментированный бинарник с отдельным профилем покрытия, а `test coverage report` объединяет совместимые результаты LLVM, сверяет хеш бинарника и сохраняет отчёт. `compile cache status` запрашивает статистику у настроенного ccache или sccache.

`perf bench baseline` сохраняет измерения, а `perf bench report` сравнивает совместимые серии и записывает HTML и JSON. Серии CI smoke подходят для проверки запуска benchmark. Для сравнения производительности используются серии с полной политикой измерения и совпадающими условиями. `perf bench probe` записывает пробный запрос Bencher локально. `perf bench publish` выполняет явную отправку.

`perf profile capture --binary app.exe --output build/perf/session --wpr-profile CPU.Light -- <args>` записывает ETL и сверяет CodeView с PDB. `perf profile report --record build/perf/session/wpr.json --output build/perf/report --html` сверяет SHA-256 записи, EXE и PDB и создаёт отчёт о CPU и ожидании потоков, folded stacks, Speedscope, Perfetto и HTML. Явный путь к `xperf.exe` можно задать через `--xperf`. Временные файлы WPR остаются в каталоге захвата. [Параметры WPR](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/wpr-command-line-options)

`build targets --profile <имя>` запрашивает настроенные цели у сборщика. `build install --target <цель> --prefix <каталог>` собирает и устанавливает артефакты. Если путь не задан, префикс выбирается под `build/install/<backend>/<конфигурация>`.

`qualify list` показывает тестовые сценарии checkout Almond Build. `qualify show <сценарий>` читает справку выбранного сценария. `qualify run <сценарий> -- <аргументы>` запускает тестовый harness и сохраняет журнал и результат в `build/qualify`. Python используется тестовыми сценариями репозитория. `deps catalog` читает встроенный снимок реестра с путями к исходным отчётам. Для изменения опции используйте `deps options set "library/*:shared=True"` и примените кандидат через `deps lock apply`, если проект объявил файл данных. Для Lua-вычислений CLI возвращает фрагмент для правки.

## Настройки сборщиков и входы кеша

`xmakesettings` задаёт `jobs`, `link_jobs`, `verbose`, `output_root` и параметры `cache`. `bazelsettings` задаёт `jobs`, `repository_cache`, `output_root` и `package_cache_root`. `conansettings { default_remote = "my-remote" }` выбирает зарегистрированный remote при работе онлайн. `--offline` использует локальный кеш. Миграция переносит эти поля из соответствующих таблиц TOML. Одноимённые локальные таблицы перекрывают значения по отдельным полям. `project explain-config --backend <имя>` показывает эффективный путь и источник настройки.

В отчёте Conan `cache.changed_inputs` перечисляет категории, которые изменились между подготовками. Для переменных передаётся только имя. Входы Conan, файлы и состав целей IDE проверяются отдельно. Кеш управляемого экспорта учитывает настройки Conan home, инструменты, закрепления, эффективный профиль и параметры экспорта. Переименование файла может обновить solution при сохранении проверенного графа Conan. Для нативного экспорта Almond повторно запрашивает граф у сборщика.

## Упаковка Conan

В managed-проекте `almond package create --profile release --offline` собирает компоненты из `package.components` выбранным backend, упаковывает заголовки, библиотеки, DLL и ресурсы, затем передаёт их Conan через `export-pkg`. Чтобы собрать бинарник с нуля, запустите эту команду из исходного проекта. Conan сохраняет ревизию рецепта, идентификатор и ревизию бинарника. В native-режиме команда вызывает `conan create` с существующим рецептом, подготовленными host/build профилями и действующим lock. Рецепт native Bazel задаёт собственные стадии сборки и упаковки. Для независимого потребителя используйте `almond package verify --profile release --consumer test_package --offline`. Он получает профили из отчёта создания пакета и запускает Conan с выбранной ревизией рецепта.

`tests/qualification/verify_rust_package.py` собирает managed Xmake и Bazel на MSVC, нативный Xmake на clang-cl с C++23 и отдельное приложение-потребитель с CMake и Ninja. Отчёт включает установленные библиотеки, проверку результатов Conan-расширения и запуск потребителя.

Для передачи готового пакета используйте `almond package cache export <archive> --reference <ref>` и `almond package cache import <archive>`. В качестве `<ref>` можно передать полный pin из отчёта `package create`, включая ID и ревизию бинарника.

`package bundle` собирает архив Conan, CycloneDX для Conan-графа, профили, lock-файлы, DLL и символы. `package sbom` обновляет отдельный отчёт CycloneDX. `package replay --consumer <каталог>` проверяет SHA-256 файлов, восстанавливает пакеты в отдельный Conan home и повторно разрешает потребителя без remote. Проверка сравнивает точные ревизии рецептов и бинарников, настройки, опции и контексты host/build. Conan пишет структурированный граф отдельно от вывода рецепта и сборщика. Упаковка и replay проверены на нативном Bazel-рецепте, который пишет в stdout из `build()`.

## Релизная проверка

Workflow `Qualify and publish Almond Rust CLI` можно запустить без публикации. Он собирает Windows x64 `.zip` и запускает квалификацию распакованного архива. В архив входят `almond.exe`, SHA-256 бинарника, сведения об исходном коммите и версиях, список зависимостей Rust, лицензии и закрепления внешних инструментов. `SHA256SUMS` публикуется рядом с архивом. Для публикации укажите исходный запуск квалификации, его attempt, тег и запуск с внешним подтверждением того же архива. Публикация повторно проверяет SHA-256 архива и коммит тега. `v1.0.0-rc.N` публикуется как GitHub prerelease.

Push в ветку `codex/qualify-rc/**/1.0.0-rc.N` запускает только сборку и квалификацию. Последний сегмент имени должен совпадать с версией Cargo. Проверка release gate для этого архива моделирует отказ при отсутствующем, проваленном или неполном отчёте. Синтетические записи из этого теста служат для проверки поведения gate.

Бинарник Windows x64 использует `VCRUNTIME140.dll` и системный UCRT. Для запуска требуется Microsoft Visual C++ v14 Redistributable x64 версии не ниже использованного MSVC toolset. Установите его на чистой Windows отдельно. Для сборки проектов дополнительно нужны MSVC Build Tools и Windows SDK либо clang-cl с тем же ABI и установленным SDK. Проверяйте запуск архива на чистой Windows отдельно от сборок на dev-хосте. [Microsoft Visual C++ Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist/)

Раннер `windows-2025` уже содержит Visual C++ Redistributable. Отдельная задача проверяет архив в Windows Server Core-контейнере с изоляцией процессов. Она требует отсутствие DLL до установки, проверяет код загрузчика Windows, устанавливает подписанный Microsoft пакет и повторяет запуск. Отчёт фиксирует версию DLL, образ контейнера и SHA-256 проверенного архива. Для клиентских сценариев Windows 10 применяется отдельная проверка платформенной матрицы.

`almond release requirements v1.0.0-rc.1` перечисляет проверки для RC. Стабильный `v1.0.0` дополнительно требует остаточные проверки платформы и IDE. Внешний отчёт имеет `schema_version = 1`, `commit`, `archive_sha256` и массив `checks` с `id`, `status`, `environment`, `method`, `receipt` и `receipt_sha256`. Передайте `*-evidence.json` и файлы подтверждения в артефакте `almond-release-manual-evidence`. Для статуса `pass` укажите относительный путь `receipt` от каталога отчёта и SHA-256 этого файла. Gate сверяет путь, содержимое и контрольную сумму. Установка Rust-CLI из локального исходника выполняется `cargo install --locked --path .`. Для возврата к предыдущему архиву укажите путь к проверенной копии `almond.exe` или восстановите установку соответствующей версии. Публикация wheel относится к прежней линии CLI.

Локальный прогон `1.0.0-rc.1` собран из отдельного Git-снимка `e69b070adf24c772a54a4c7a80a4a0edcf9df2d6` под `build/q/rc-candidate-src`. ZIP и отчёты лежат в `target/release-qualification-rc1`. Распакованный CLI запустился на Windows 11 build 22631 с PATH из System32, создал проект и прочитал `almond.lua`. `dumpbin` подтвердил зависимости от системных DLL, `VCRUNTIME140.dll` и UCRT. Установка через `cargo install --locked --offline` дала бинарник с тем же SHA-256. На этом dev-хосте уже установлен Visual C++ Redistributable 14.52.37029.0. Чистая runtime-среда проверяется отдельно.

Тот же архив прошёл управляемый Lua-сценарий с MSVC и миграцию TOML с профилями `debug` и `release-shared-ffi` через Xmake и Bazel. Отчёты сохранены в `build/q/rcm/contract.json`, `build/q/rct-x/contract.json` и `build/q/rct/contract.json`. Отчёты нативных сборок с обоими форматами решения сохранены в `build/q/rcn-x/contract.json` для Xmake и `build/q/rcb/contract.json` для Bazel.

Локальный запуск PowerShell-этапа release gate из workflow отклонил отсутствующую, проваленную и неполную проверки, другой SHA-256 архива и несовпадающий тег. Полный набор синтетических свидетельств проверил вывод `prerelease=true`. Отчёт `gate-rehearsal.json` фиксирует этот прогон. Для публикации нужны результаты GitHub Actions и реальные свидетельства из списка `release requirements`.

## Контрольный прогон Python

Запускайте проверки из корня репозитория в новом каталоге `--work`. Сценарий создаёт отдельные managed и native проекты и кеши Conan. Он экспортирует локальный тестовый пакет, проверяет сборку и запуск в Debug и Release, собирает вторую цель и сравнивает lock и GUID между экспортами.

Контрольные данные Python CLI 0.4.0 собраны на Windows x64, MSVC 19.52, Xmake 3.1.2 и Conan 2.34.0. В [снимке](../../tests/qualification/fixtures/cli-migration/python-0.4.0-windows-xmake.json) сохранены 121 команда, выбранные профили, наблюдавшиеся GUID, SHA-256 lock-файлов и фазовые замеры. Замеры зависят от машины и служат исходными данными для сравнения.

```powershell
& .venv/Scripts/python.exe -B tests/qualification/verify_cli_migration.py --work build/q/cli-migration-baseline
```

`--mode managed` и `--mode native` запускают отдельные половины. `--help-only` снимает справку и код ошибки разбора без подготовки сборщика. `contract.json` содержит stdout в разобранном виде, справку, значения профилей, SHA-256 lock-файлов, идентификаторы проектов и интервалы. Дочерние журналы сохраняются рядом. Cold означает первый экспорт в свежем проекте после init и добавления требования. Warm и unchanged повторяют экспорт без правок. Измеренные фазы охватывают подготовку Conan, Xmake configure, создание нативных фрагментов и публикацию.

`--almond <путь>` направляет команды сквозного сценария в проверяемый бинарник. С `--help-only` отчёт сохраняет код завершения, stdout и stderr кандидата для каждого пути из справки Python CLI. Rust отвечает на все 121 сохранённый путь справки. Для команд с типизированными аргументами актуальные флаги показывает справка Rust. Сквозной режим проверяет команды CLI, нативную сборку и файлы решения. Интерактивные действия IDE и поддержку `.slnx` квалифицируйте отдельными сценариями из [плана](../../openspec/changes/migrate-almond-build-to-rust-and-lua/tasks.md).

## Сборка Rust CLI на Windows

```powershell
cargo test --locked -p almond-build-cli
cargo +1.89.0 test --locked -p almond-build-cli
cargo tree --locked -d
cargo run --locked -p almond-build-cli -- --workspace tests/qualification/fixtures/cli-migration/managed project info
cargo run --locked -p almond-build-cli -- --workspace tests/qualification/fixtures/cli-migration/native project profile list
```

Windows x64 использует MSVC ABI. Для проверки альтернативного компилятора нативных частей Rust CLI задайте `CC_x86_64_pc_windows_msvc` и `CXX_x86_64_pc_windows_msvc` путём к `clang-cl.exe`, а `AR_x86_64_pc_windows_msvc` путём к `llvm-lib.exe`. Цель Cargo остаётся `x86_64-pc-windows-msvc`. Для проекта C++ закрепления MSVC, clang-cl и Windows SDK находятся в `resources/config/windows-tools.json`.

Проверочные прогоны использовали vendored Lua 5.4 через `mlua` с features `lua54`, `vendored`, `serde`. `process-wrap` использует `std`, Windows Job Objects и Unix process groups. Проверки Windows подтвердили независимое чтение потоков, тайм-аут, исходный код завершения и отмену дерева с процессом второго поколения. Кандидат `.slnx` принят MSBuild 18.12.3.

Windows CLI завершает фоновые помощники сборки, унаследовавшие каналы вывода, после завершения основного процесса. Ошибки Windows Loader дочерних инструментов возвращаются в коде завершения и журналах. В проверке с отсутствующей DLL процесс вернул `0xc0000368` и завершился без окна.

Версии фиксирует `Cargo.lock`. Прямые зависимости с вариантами MIT или Apache-2.0 включают `clap`, `ctrlc`, `pathdiff`, `process-wrap`, `serde`, `serde_json`, `tempfile`, `thiserror` и `toml`. `mlua` и `quick-xml` декларируют MIT. `globset` и `walkdir` декларируют MIT или Unlicense. `dunce` декларирует CC0-1.0, MIT-0 или Apache-2.0. `blake3` декларирует CC0-1.0, Apache-2.0 или Apache-2.0 с исключением LLVM. Для точных выражений и транзитивных зависимостей используйте `cargo metadata --locked --format-version 1`. Дерево Windows показывает две линии `syn` в макросах и две линии `windows-sys` в обёртках консоли и терминала.

## Managed Lua, Conan, Xmake и MSBuild

```powershell
cargo build --locked -p almond-build-cli
& .venv/Scripts/python.exe -B tests/qualification/verify_rust_managed.py --work build/q/rust-managed-msvc --msbuild $msbuild --compiler msvc
& .venv/Scripts/python.exe -B tests/qualification/verify_rust_managed.py --work build/q/rust-managed-clang --msbuild $msbuild --compiler clang-cl
```

Перед запуском установите `$msbuild` в абсолютный путь к MSBuild Visual Studio. Сценарий принимает `--conan`, `--xmake` и `--almond` для явных путей. Прямые вызовы `target/debug/almond.exe` могут использовать `ALMOND_CONAN_PATH`, `ALMOND_XMAKE_PATH` и `ALMOND_CLANG_CL_PATH`.

Оба прогона собирают и запускают `app` в Debug и Release, проверяют Conan host component, tool requirement в build-контексте и вызов Winsock. Они проверяют Build, Rebuild и Clean через MSBuild для обоих форматов. Расширенный прогон с clang-cl в `build/q/rm-msbuild-a/contract.json` также проверяет импорты `.props` и `.targets`, пустой фильтр, добавление, переименование и удаление файла, одновременный экспорт, именованный запуск и сохранение GUID после переноса рабочей копии и смены формата. Интерактивное открытие и остановка в отладчике требуют отдельной проверки.

В отличие от фаз старого Python-маршрута, Rust экспортирует `.vcxproj` и solution из модели напрямую. При совпадении входов Conan граф берётся из локального состояния. В `timing_ms` отдельно видны подготовка Conan, конфигурация и действие Xmake для `build`, а также поиск файлов, метаданные и публикация для `ide generate`. Адаптер из `cargo test` подтверждает число вызовов Conan, смену кеша после изменения env и неизменность lock.

## Native Xmake и обновление решения

```powershell
& .venv/Scripts/python.exe -B tests/qualification/verify_rust_native.py --work build/q/rust-native-msvc --msbuild $msbuild --compiler msvc
& .venv/Scripts/python.exe -B tests/qualification/verify_rust_native.py --work build/q/rust-native-clang --msbuild $msbuild --compiler clang-cl
```

Нативный сценарий читает авторский `conanfile.py` и применяет подготовленное Conan окружение к авторскому `xmake.lua`. Проверка сопоставляет точные имена целей, порядок зависимостей, файлы и выходы с текущими метаданными Xmake, проверяет build-context через переменную окружения и сверяет исходные файлы по байтам. Conan активируется отдельным вызовом `cmd.exe` для фиксированной `conanbuild.bat`. При запуске отдельного инструмента обычная CLI-команда поддерживает `.exe` и сообщает о необходимости указать настоящий executable для `.cmd` или `.bat`.

Среда запуска использует явный путь из `ALMOND_CONAN_PATH`, `ALMOND_XMAKE_PATH` или `ALMOND_CLANG_CL_PATH`, если он задан. Иначе выбирается исполняемый файл из PATH. В нативном режиме `ALMOND_VS_ROOT` переопределяет обнаружение Visual Studio через `vswhere`. Профили Conan разделяют host и build. Вызов из `.vcxproj` передаёт выбранные инструментальные пути и Conan home. Almond добавляет каталог выбранного `clang-cl` в PATH процесса Xmake для проверки тулчейна. Сквозные проверки Xmake/MSVC и Xmake/clang-cl прошли при исходном PATH из `System32`, Windows и Wbem.

`almond env setup --backend xmake|bazel` проверяет MSVC/clang-cl, SDK и Conan. При отсутствии совместимого сборщика команда загружает закреплённый исполняемый файл в `build/tools` и проверяет SHA-256. `--offline` использует установленные и уже подготовленные файлы. Conan и Visual Studio Build Tools предоставляются отдельно.

`ide generate --database "IDE export/compile_commands.json"` сохраняет базу выбранного профиля Xmake, а при экспорте всех профилей использует профиль по умолчанию. `build configure --database <файл>` экспортирует базу активного профиля, по умолчанию в его каталог подготовки. При совпадающих каталоге, конфигурации и окружении байты совпадают с непосредственным экспортом Xmake. Чужой файл на запрошенном пути защищён инвентарём. `ide refresh` повторяет последний запрос, а `ide refresh --request <id>` использует запрос конкретного решения.

В Visual Studio выберите **Build** у проекта `Refresh Solution`. В Rider выберите конфигурацию запуска **Refresh Solution (sln)** или **Refresh Solution (slnx)** и нажмите **Run**. Оба действия используют сохранённые параметры экспорта, готовят проект по действующему lockfile и обновляют ранее запрошенную базу компиляции. Visual Studio выводит подсказку в журнале сборки. Rider 2026.3.1 перечитал дерево открытого `.sln` после добавления и удаления файла. Если дерево не обновилось, выполните **File → Reload All from Disk** в Rider или заново откройте решение в Visual Studio.

В Visual Studio действие `Refresh Solution` прошло через `devenv.com /Build /Project` с сохранённым запросом. Добавленный исходник появился в ранее выбранной базе компиляции. `verify_rust_native.py --vsxmake` сравнил Rust-экспорт с Xmake 3.1.2 на нативном проекте с самописным правилом. Обе проекции содержали `core.cpp` и сгенерированный `metadata.hpp`.

Отчёты нативного прогона находятся в `build/q/rn-4fbdc2/contract.json` и `build/q/rn-1074cf/contract.json`. Проверки с PATH только из System32 находятся в `build/q/rn-ef0f82/contract.json` и `build/q/rm-9af2ba/contract.json`.

## Сопоставимые замеры генерации solution

`tests/qualification/verify_rust_performance.py` сравнивает Python CLI 0.4.0 и оптимизированную Rust-сборку на отдельных копиях Almond Math. Оба экспортировали один и тот же набор пользовательских проектов во всех профилях с одинаковым Conan lock. В прогоне `build/q/rperf2/contract.json` первый экспорт занял 57,2 с на Python и 13,0 с на Rust. Rust потратил 12,8 с на подготовку метаданных и 129 мс на рендеринг и публикацию. Два повтора заняли 34 и 22 мс, с нулём вызовов инструментов и нулём записей. Python на тех же повторах снова выполнял Conan, конфигурацию Xmake и экспорт нативных проектов. Один такой прогон характеризует условия этого хоста и размер проекта.

## Нативный Bazel

```powershell
almond --bazel-path $bazelisk build --profile debug --target //tools:probe --build-missing
almond build configure --profile debug --target //tools:probe --database "IDE/compile_commands.json"
almond build run --profile debug --target //tools:probe -- "two words"
```

Этот маршрут использует закреплённый Bazel 9.2.0, существующие `MODULE.bazel`, `BUILD.bazel` и `conanfile.py`. Платформы `//:msvc` и `//:clang_cl` объявляются в нативном проекте. Выходы изолированы по профилям вне Bazel workspace. `ALMOND_BAZEL_OUTPUT_ROOT` выбирает общий каталог, по умолчанию используется `almond-bazel` в системном временном каталоге. При первом запуске CLI создаёт `MODULE.bazel.lock`, последующие действия требуют согласованного закрепления. `build configure` возвращает метку, класс и конфигурацию из `cquery`, а `--database` использует аргументы `CppCompile` из `aquery` с рабочим каталогом Bazel. `build clean --target` удаляет выходы выбранной цели, вызов без цели очищает профиль.

`tests/qualification/verify_rust_bazel.py` проверяет нативную сборку и запуск с Conan host/build и Winsock. Отчёты MSVC и clang-cl находятся в `build/q/rb-msvc/` и `build/q/rb-clang/`. Дополнительные записи `compile-contract.json` подтверждают экспорт базы компиляции. [Настройка Bazel под Windows](https://bazel.build/versions/9.2.0/configure/windows) · [Вывод configured query](https://bazel.build/query/cquery)

## Манифесты и формат результатов

Тесты читают managed и native Lua, проверяют выбор профиля, импорты, env и ошибки. `env` возвращает `nil` для отсутствующей переменной и строку для заданной, в том числе пустую. В перечень входов попадает имя переменной. `include` разрешает путь относительно вызывающего файла внутри рабочего пространства и регистрирует прочитанный файл. `workspacepath("include")` разрешает путь от корня проекта, а `pathjoin(sdk, "Include")` добавляет относительные сегменты. `externalincludedirs` и `externallibdirs` принимают абсолютные пути SDK. Ошибка Lua или превышение лимита вычислений прекращает операцию до генерации файлов. Старые TOML-схемы доступны командам инспекции, включая различие значений `mode` по умолчанию между схемами 1 и 2.

`project init --managed` создаёт Lua и исходник. `project init --native` создаёт Lua, Conan recipe и выбранные файлы Xmake или Bazel. `project adopt --backend xmake|bazel` регистрирует существующие нативные файлы. `deps why <имя>` показывает цепочку от workspace до пакета, компонента или системной библиотеки. `deps graph --view tree|json|dot` включает разрешённые Conan узлы с host/build-контекстом. Поле `target_source` сообщает источник связей. Управляемый маршрут берёт связи из Lua, а нативный получает настроенные цели, `syslinks` и ссылки на Conan components от Xmake одним запросом на профиль.

`almond project check-lua` проверяет синтаксис Lua 5.4 и показывает расположение ошибки без выполнения манифеста. Чтобы проверить отдельное расширение, укажите его путь. `--stylua <путь>` дополнительно запускает StyLua с `--check --verify`. Сгенерированные Premake-подобные области используют `-- stylua: ignore start/end`, чтобы сохранить отступы настроек после `workspace`, `profile` и `project`. Вынесенные Lua-функции можно проверять и форматировать обычным StyLua.

В `almond.lua` можно указать `tools { xmake_path = "tools/xmake.exe" }`. `almond.local.toml` поддерживает секцию `[tools]` с полями `conan_path`, `xmake_path`, `bazel_path`, `clang_cl_path`, `vs_root`, `conan_home` и секцию `[ide]` с `solution_dir`. Относительные пути считаются от рабочего пространства. Явные флаги, например `--xmake-path`, имеют приоритет над локальной и проектной настройками, затем используются окружение и значения по умолчанию. `project explain-config --profile debug` показывает эффективный профиль, настройки и их источники. Для вычисляемых переменных и launch-окружения он выводит имена. В результатах подготовки `conan.cache` сообщает ключ, причину попадания или промаха, файлы и имена переменных окружения.

Для управляемых требований можно указать `dependencyfile "almond-deps.toml"` в области workspace и хранить декларации отдельно.

```toml
[[host]]
reference = "almond-cli-fixture/1.0"
bindings = [{ target = "core", component = "api", visibility = "public" }]
options = { with_marker = "True" }

[[build]]
reference = "almond-cli-generator/1.0"
```

Файл требований подключается явно. При таком выборе `hostrequire` и `buildrequire` в Lua вызывают ошибку. Строковые значения Conan options передаются в соответствующие host или build profiles. Изменения файла можно применять через кандидаты `deps add`, `deps remove` и `deps update`.

### LuaLS для `almond.lua`

Объявления Almond DSL дают LuaLS сигнатуры команд, допустимые значения и поля таблиц, например `pch.header` и `pch.exclude`. В этом репозитории библиотеку объявлений подключает `.luarc.json`. Область действия команд и порядок вызовов проверяет Almond при чтении манифеста. [Файл объявлений](../../resources/luals/almond-build.lua) · [Настройки проекта](../../.luarc.json)

Запустите `almond tools luals` из проекта. Команда устанавливает декларации в `.almond/luals/almond-build.lua` и добавляет этот каталог в `workspace.library` существующего `.luarc.json` или `.luarc.jsonc`. При отсутствии файла создаётся `.luarc.json`. Команда сохраняет существующие параметры и комментарии, задаёт Lua 5.4 при отсутствии версии и пропускает запись при повторе без изменений.

Стандартный `package` в Lua содержит настройки и состояние загрузчика модулей, например `package.path` и `package.loaded`. LuaLS поддерживает и стандартную библиотеку для обычных Lua-скриптов, и вызов `package { ... }` в манифесте. Если ранее добавляли `"package": "disable"` в `runtime.builtin`, этот параметр можно убрать. При выполнении `almond.lua` имя `package` принадлежит команде Almond, а файлы манифеста подключаются через `include`. [Руководство Lua 5.4](https://www.lua.org/manual/5.4/manual.html#6.3)

Если Rider передаёт LuaLS папку с вынесенным solution, добавьте `Lua.workspace.library` с абсолютным путём к `.almond/luals` проекта в **Configuration** сервера LSP4IJ. LuaLS отдаёт приоритет `.luarc.json` или `.luarc.jsonc` в корне открытого рабочего пространства. [Конфигурация LuaLS](https://luals.github.io/wiki/configuration/)

## Состав решения и именованный запуск

```lua
workspace "example"
    solutiondir "IDE"
    solutionitems { "README.md", ".editorconfig" }
    ideproject("Diagnostics", "tools/diagnostics.vcxproj", { group = "Tools/Diagnostics", build = true })

profile "debug"

project "app"
    kind "executable"
    files { "src/*.cpp", "src/empty/**/*.cpp" }
    projectgroup "Application/Tools"

launch "probe"
    launch_target "app"
    working_directory "samples"
    arguments { "--verbose", "two words" }
    environment { ALMOND_MODE = "probe" }
```

`buildinide(false)` исключает управляемую цель из Build Solution. Для `ideproject` действует `build = false` по умолчанию. Внешний `.vcxproj` сохраняет свой GUID и имеющиеся конфигурации x64. Когда в solution выбран профиль, для которого у проекта нет конфигурации, MSBuild пропускает внешнюю сборку. Файлы `.vcxproj` и `.filters` внешнего проекта принадлежат автору.

Visual Studio по умолчанию получает `.slnx`, Rider получает `.sln`. Флаг `--solution-format sln|slnx` переопределяет этот выбор.

Visual Studio 18.12.1 открыла оба формата и выполнила Build, Rebuild и Clean для тестовых решений. `almond ide debug visual-studio --profile debug --solution <путь>` подключился к именованному запуску в обоих форматах, а приложение подтвердило аргументы, рабочий каталог и окружение. В `.sln` зафиксирована остановка в `wmain`. Тестовые вручную написанные внешние `.vcxproj` выдавали предупреждения design-time IntelliSense и прошли обычную сборку.

Rider 2026.3.1 (RD-263.8311.205) открыл оба формата управляемого и нативного C++-решения. В управляемом `.sln` прошли Build, Rebuild, Clean и именованный запуск с обоими профилями. В `.slnx` отладчик остановился на строке `wmain` с `argc = 6`, после продолжения приложение подтвердило рабочий каталог, окружение и аргументы. Нативный Xmake `.sln` прошёл Run, Clean, Rebuild и Debug в `wmain`. Нативный `.slnx` прошёл Run. Приложение успешно загрузило DLL из отдельного каталога через окружение именованного запуска. JetBrains классифицирует поддержку C++ в `.slnx` как экспериментальную. [Форматы проектов Rider](https://www.jetbrains.com/help/rider/Supported_project_file_formats.html)

Сквозные отчёты CLI и MSBuild на Lua сохранены в `build/q/r-actions-managed/contract.json` и `build/q/r-actions-native/contract.json`. Нативный прогон проверил две цели, Conan host и build, `ws2_32`, debug/C++20, release/C++23 и совпадение исходников и сгенерированного заголовка с `vsxmake`. Журналы `devenv-*.log` содержат отдельные вызовы Build, Rebuild и Clean Visual Studio.

Нативный Bazel `.sln` в Rider выполнил именованный запуск и прочитал `runtime.txt` через `RUNFILES_MANIFEST_FILE`. Тот же сценарий прошёл через CLI. Консоль подтвердила содержимое файла, рабочий каталог, окружение и аргументы.

В многопрофильном решении Bazel исходные заголовки остаются в дереве, а для одного и того же генерируемого заголовка экспорт выбирает путь по профилю базы компиляции. Разные выходные файлы доступны по своим путям. Выбранный генерируемый файл появится на диске после сборки соответствующего профиля.

Build и Rebuild передают диагностику компилятора в MSBuild с путём, строкой и колонкой, когда её сообщил компилятор. Rider 2026.3.1 показал предупреждение MSVC `C4005` при успешной сборке. При ошибке `C2338` он показал оба сообщения отдельно и открыл соответствующие строки по ссылкам. MSBuild принял предупреждение и ошибку с координатами clang-cl при сборке Bazel. Журналы сохранены в `build/q/rv-ui/diagnostic-msbuild-error.log` и `build/q/rider-bazel-gui/diagnostic-msbuild-error.log`.

`ide generate --targets app tools` выбирает имена точно. `--target-query "kind=executable,group=Application/**"` применяет совместные критерии `name`, `kind` и `group`. Решение включает зависимости выбранных целей, а `selected_targets` возвращает исходную выборку. `build run --launch probe` собирает цель и запускает её с именованными параметрами. `ide generate visual-studio --launch probe` записывает те же настройки в `.almond.props`, которая импортируется вместе с локальными настройками MSBuild. Для Rider экспорт также записывает `.run/almond-*.run.xml`. Выберите **Almond <цель> - <launch>** и установите профиль в селекторе конфигураций решения. До запуска Rider соберёт цель и применит параметры активного профиля, включая пути поиска DLL и переменные Bazel runfiles. C++20 и C++23 экспортируются в настройки анализа C++ по профилям.

Публикация решения проверяет владение всеми изменяемыми файлами до замены, записывает журнал и подготавливает новые байты отдельно. Следующая публикация возобновляет прерванную замену под блокировкой workspace. Если с момента прерывания файл изменился вручную, Almond останавливает восстановление и указывает путь. Повторный экспорт одинаковых входов оставляет существующие файлы без перезаписи.

При отсутствии `--format` команды возвращают напрямую объект результата. `--format json` возвращает один объект с `schema_version = 1`, `event`, `operation`, `task_id`, `target`, `status`, `diagnostic_code`, `diagnostic`, `artifacts` и `result`. `--format ndjson` использует ту же схему и сообщает `operation_started` и `operation_finished`. Отсутствующий контекст передаётся как `null`, а пустой список артефактов как `{}`. Вывод дочерних инструментов сохраняется в файлах отдельно от stdout Almond. `--format human` поддерживает `--color auto|always|never`. `--non-interactive` запрещает интерактивный ввод.

| Код | Результат |
| --- | --- |
| `0` | Успех, справка или версия. |
| `1` | Ошибка операции. Для дочернего процесса исходный код и журналы входят в диагностику. |
| `2` | CLI отклонил аргументы. |
| `124` | Истёк тайм-аут дочернего процесса. |
| `130` | Дочерняя операция отменена. |

## Точки перехода с Python

| Текущая точка | Владелец после переноса | Проверка |
| --- | --- | --- |
| `src/almond_build/cli.py`, регистрация команд, `tools/_checkout.py` | Rust CLI и явная диагностика места установки | Сравнить справку, выходы, версии и коды с зафиксированным контрактом. Запустить бинарник вне checkout. |
| `scripts/bootstrap.py`, `bootstrap.ps1`, `doctor.py`, `tools/setup_dev.py` и соответствующие передатчики из `tools/` | Rust обнаруживает и подготавливает инструменты, передатчики сохраняются на переходный период | Выполнить setup и doctor с установленными средствами в чистой оболочке. Проверить явные пути, offline и полезную диагностику отсутствующего инструмента. |
| `scripts/conan_lock.py`, `conan_workspace.py`, `tools/conan_lock.py`, `integrations/conan_graph.py` | Rust-адаптер standalone Conan. Conan выполняет рецепты и python_requires | Сопоставить host/build, ревизии и кандидаты пересмотра lock. Пройти build/package/run при отсутствии Python в PATH. |
| `scripts/bazel.py`, `integrations/msvc_bazel_driver.py` и подготовленные Bazel-входы | Rust runner и драйвер компилятора. Bazel исполняет Starlark | Собрать нативную цель напрямую и из IDE. Проверить MSVC и clang-cl, аргументы и команды compilation database. |
| `project/managed_guard.py`, зависимости guard в шаблонах Conan/Xmake/Bazel | Rust-проверка подготовленных данных. Нативные шаблоны остаются входами своих инструментов | Проверить прямую нативную сборку по lock, устаревшие входы и запуск без Almond и Python в PATH. |
| `scripts/solutions.py`, `ide_action.py`, `ide_visual_studio_attach.ps1` | Rust exporter и подготовленные IDE-команды. MSBuild и нативный отладчик используются напрямую | Выполнить Build Project, Build Solution, Rebuild, Clean, Run и Debug из Rider и Visual Studio. |
| `scripts/quality.py`, `tools/quality.py`, `scripts/llvm_coverage.py` | Rust runner инструментов качества, компиляционной базы и покрытия | Проверить запуск существующей конфигурации линтера и сопоставить отчёт покрытия с фактическим бинарником. |
| `scripts/shaders.py`, `tools/shaders.py` | Rust-оркестрация внешних компиляторов и валидаторов | Сверить набор команд, выходы SPIR-V, статус валидации и диагностические журналы. |
| `scripts/benchmarks.py`, `bencher_history.py`, `profile_report.py` | Rust запускает цели, сравнивает серии, готовит запросы Bencher и отчёты WPR | Сверить результаты, политику измерения и привязку записи к бинарнику и символам. |
| `src/almond_build/release.py`, workflow wheel и вспомогательные рецепты упаковки | Rust проверяет и собирает описание архива. GitHub Actions публикует проверенный архив | Проверить один и тот же архив и SHA коммита, лицензии, поставляемый runtime и пререлизный тег. |

Rust-бинарник управляет штатными маршрутами. Conan выполняет рецепты в своей среде. Проверки из checkout могут запускать явно перечисленные Python-скрипты через `almond qualify run`. Собственные Python-расширения потребителя остаются зависимостью того этапа, который их запускает.
