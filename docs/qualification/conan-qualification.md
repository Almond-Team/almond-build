# Проверка графа Conan

## Введение

Пример использует отдельно выбранные `host.profile` и `build.profile` из [подготовки Windows](../guides/windows-setup.md). Потребитель объявляет каждую библиотеку, которую использует напрямую. В [ромбе Eigen](../../examples/qualification/graph/diamond/conanfile.txt) потребитель требует Eigen и небольшую библиотеку-адаптер. Адаптер тоже объявляет Eigen как публичную зависимость.

## Воспроизведение

Выполните из корня checkout с Conan из Python-окружения. Пример использует отдельный Conan cache и ранее выбранные параметры Windows-тулчейна.

```powershell
$env:CONAN_HOME = Join-Path $PWD 'build/qualification/conan-home'
$conf = python scripts/doctor.py --toolchain-only --write-profiles | ConvertFrom-Json
conan export examples/qualification/graph/eigen-bridge
conan graph info examples/qualification/graph/diamond `
  -pr:h $conf.profiles.host -pr:b $conf.profiles.build --format=json
python tests/qualification/verify_conan_graph.py --host $conf.profiles.host --build $conf.profiles.build
```

## Контракт и проверяемые результаты

При обновлении рецепта потребителя сверяйте разрешённые версии и опции с [политикой](../../examples/qualification/graph/policy.json). `check_policy.py` читает JSON из `conan graph info` и проверяет согласованный host-граф. Версия Eigen для примера — `5.0.1`, опция адаптера `alignment` — `16`. Профиль не переопределяет требования компонентов без проверки.

[Lock-файл примера](../../examples/qualification/graph/lock/conan.lock) фиксирует ревизию `almond-minimal/1.0` для запроса диапазона. Проверка добавляет рецепт `1.1` и сравнивает результат с lock-файлом и без него. Build-time `almond-qualification-stamp` проверяется отдельно от хостовых заголовков.

Пример `macro-consumers` собирает двух потребителей header-only адаптера. Оба используют `EIGEN_MAX_ALIGN_BYTES=16`. Если установить вариант `32`, подготовка прекращается с указанием пакета и обоих значений. Компоненты статической библиотеки и их видимость проверяются [независимым Xmake-потребителем](../guides/conan-xmake.md).

## Границы проверки

Проверка охватывает граф и закрепление версий у примеров, а также отказ при несовместимых публичных определениях. Для выпуска используйте профили реального потребителя и проверяйте идентификаторы готовых бинарников отдельно. [Поставка и проверка кеша](../guides/conan-delivery.md)
