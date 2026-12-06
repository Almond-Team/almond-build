# Сборка Xmake с Conan

## Введение

Подготовьте Windows x64 по [инструкции](windows-setup.md). Conan выбирает версии, библиотеки и профили. Xmake получает их из `almond-deps.json` и `almond-toolchain.json` и выполняет сборку. Рецепты используют закреплённую ревизию `almond-build/0.1.0`. При обновлении интеграционного рецепта обновите её во всех потребителях.

## Пример пакетной сборки

Выполните из корня репозитория. Выберите доступный в окружении `python.exe` с Conan 2.34.

```powershell
$python = (Get-Command python.exe).Source
$env:CONAN_HOME = Join-Path $PWD 'build/q/conan'
$profile = & $python -B scripts/doctor.py --toolchain-only --write-profiles `
    --compiler msvc --cppstd 20 --mode debug | ConvertFrom-Json
$profiles = @('-pr:h', $profile.profiles.host, '-pr:b', $profile.profiles.build)

conan export conan/almond-build
conan export examples/qualification/private
conan create examples/qualification/native @profiles --no-remote --build=missing
conan build examples/qualification/consumer @profiles --no-remote -of build/q/consumer
& (Get-ChildItem -LiteralPath build/q/consumer -Filter almond_qual_consumer.exe -Recurse).FullName
```

Для локальной сборки того же исходного проекта выполните `conan build examples/qualification/native @profiles --no-remote -of build/q/local`. Рецепт вызывает тот же Xmake. Помощник `Xmake` отдельно конфигурирует, собирает и устанавливает цели. `XmakeToolchain` связывает архитектуру, компилятор, стандарт, CRT, SDK и режим с каталогом конфигурации под `build/conan/`. `XmakeDeps` передаёт интерфейс выбранных компонентов и сохраняет порядок архивов. [Описание cpp_info](https://docs.conan.io/2/reference/conanfile/methods/package_info.html)

## Компоненты и модули

Компонент `almond-qual-native::core` экспортирует свои заголовки и `ALMOND_CORE_LEVEL`. Он указывает приватный компонент `almond-qual-private::archive`, содержащий `.lib`. Компонент `implementation` предоставляет заголовки приватной библиотеки для сборки производителя. Конечный потребитель получает архивы `core → private`. Независимый компонент `extra` имеет собственные заголовки и определения.

Пакет поставляет исходники модульного интерфейса `partition.cppm` и `qualification.cppm` рядом с архивом. Потребитель собирает IFC или PCM для своего профиля и линкует объект интерфейса один раз. В архиве производителя находится реализация, которую вызывает этот интерфейс.

## Воспроизведение квалификации

Нативная проверка устанавливает пакет, запускает независимого потребителя и повторяет тест с локальной сборкой. Она меняет partition в копии примера и сравнивает объект импортёра с независимой целью. Неверный CRT проверяется отдельным запуском подготовки.

```powershell
& $python -B tests/qualification/verify_xmake.py --conan-home $env:CONAN_HOME `
    --host $profile.profiles.host --build $profile.profiles.build
```

## Ограничения

Установите потребителя с теми же host-профилем, стандартом, CRT и совместимыми версиями тулчейна. При `--no-remote` рецепты и готовые зависимости либо их исходники должны быть в используемом Conan cache. Квалифицированные компиляторы и сценарии перечислены в матрице. [Матрица сборки](../qualification/build-qualification.md)
