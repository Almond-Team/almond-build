# Потребление Conan-пакета в Bazel

## Введение

Bazel 9.2.0 и `rules_cc` 0.2.25 зафиксированы в manifest и корневом `MODULE.bazel` примера. Корневой проект владеет выбором версии правил. Он подключает расширение, созданное `BazelDeps`, через `use_extension` и добавляет два Conan-репозитория через `use_repo`. [Bazel Central Registry](https://registry.bazel.build/modules/rules_cc/0.2.25/) [Conan BazelDeps](https://docs.conan.io/2/reference/tools/google/bazeldeps.html)

## Пример потребителя

В копии нативного примера зарегистрируйте Bazel через `almond project adopt --backend bazel`. Подготовьте пакеты для того же Conan host-профиля и импортируйте их в локальный кеш. Скопируйте два патча из `resources/bazel/patches/` рядом с `MODULE.bazel`. [Подготовка пакетов](conan-delivery.md)


```powershell
almond env setup --backend bazel --profile debug
almond build --backend bazel --profile debug --target //:module_consumer --build-missing
almond build run --backend bazel --profile debug --target //:module_consumer
```


## Метаданные профиля и компоненты

Almond выбирает совместимый установленный Bazel или Bazelisk. Host-профиль определяет целевой компилятор, стандарт и CRT. Для нативного проекта Conan-рецепт передаёт метаданные адаптеру через `almond-bazel.json`. Conan отдельно получает build-профиль для своих инструментов.

Цель `//:consumer` получает компонент `core`. BazelDeps импортирует обе статические библиотеки из кеша Conan, публичный заголовок и `ALMOND_CORE_LEVEL`. Для проверки поставки готовые пакеты можно перенести в чистый `CONAN_HOME` через `conan cache save --no-source` и `conan cache restore`. До вызова Bazel следует экспортировать тот же `python_requires` и повторить установку потребителя с `--no-remote`.

## Именованные модули

Цель `//:module_consumer` импортирует исходный модуль из того же пакета. Корневой `MODULE.bazel` применяет два патча `rules_cc` 0.2.25. Для MSVC адаптер передаёт вывод компилятора и сканера в UTF-8 и включает импортированные IFC из карты модулей в зависимости компиляции. Для clang-cl требуется `clang-scan-deps.exe` из той же установки LLVM. Bazel использует его зависимости заголовков и импортированные PCM, а линковку выполняет инструмент из выбранного профиля. [Отчёт квалификации](../qualification/build-qualification.md)

## Ограничения

Bzlmod и Conan имеют раздельные lock-файлы. Для воспроизведения под другим профилем подготовьте новый каталог, метаданные Conan и отдельный рабочий корень Bazel. Проверка импортированных модулей относится к закреплённому `rules_cc` с указанными патчами. [Модули и компиляторы](../qualification/build-qualification.md#именованные-модули)
