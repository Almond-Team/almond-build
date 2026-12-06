# Опциональные численные зависимости Windows x64

## Введение

Квалификация использует маленькие самостоятельные потребители. Каждый Conan-сценарий выбирает библиотеку явно. У варианта `none` пустой внешний host-граф. Общий список кандидатов и источников находится в [реестре зависимостей](../reference/dependencies.md#cpu-simd-и-математические-библиотеки).

## Подготовка и результаты

Для внешнего провайдера укажите каталог SDK или проверяемый архив. Для сценария Conan используйте отдельно подготовленный профиль и новый каталог `--work`. Сводка в каждом разделе указывает точный провайдер и проверенную операцию.

## Внешние BLAS и LAPACK

### Intel oneMKL

`verify_vendor_blas.py` проверяет явно указанный `--vendor-root`. Для локального теста можно распаковать официальные Windows wheels `mkl`, `mkl-devel` и `mkl-include` версии 2026.2.2 в рабочий каталог. Сценарий сверяет SHA-256 всех трёх архивов и проверяет версию из заголовка и функции `mkl_get_version`. Интерфейс SDK сообщает 2026.0.2, строка выпуска сообщает 2026.2. Артефакты приложения связываются с выбранным LP64 или ILP64 интерфейсом, `mkl_sequential` и `mkl_core`. Тест проверяет CBLAS GEMM, решение через LAPACKE и один поток. [Получение oneMKL](https://www.intel.com/content/www/us/en/developer/tools/oneapi/onemkl-download.html) · [Интерфейсные библиотеки oneMKL](https://www.intel.com/content/www/us/en/docs/onemkl/developer-guide-windows/2026-2/layered-model-concept.html)

Режим `--package` собирает локальный Conan-пакет из согласованных заголовков, импортных библиотек и DLL выбранного слоя. Хеш манифеста происхождения входит в `package_id`. Пакет сохраняет лицензии исходной поставки. Квалификация повторяет тот же тест из пакета для каждого ABI. Для публикации нужно проверить условия Intel Simplified Software License и список разрешённых к распространению файлов конкретного выпуска. [Условия поставки библиотек Intel](https://www.intel.com/content/www/us/en/developer/articles/guide/installing-performance-libraries-using-nuget.html)

#### Примеры LP64 и ILP64

```powershell
python -B tests/qualification/verify_vendor_blas.py --vendor onemkl --vendor-root D:/SDKs/oneapi --abi lp64 --work build/q/mkl-lp
python -B tests/qualification/verify_vendor_blas.py --vendor onemkl --mkl-wheels build/tools/onemkl/2026.2.2 --abi ilp64 --package --work build/q/mkl-ilp
```

Для второго сценария каталог кеша содержит исходные архивы `mkl.whl`, `mkl-devel.whl` и `mkl-include.whl` версии 2026.2.2. Хеши закреплены в сценарии. Возьмите исходные файлы из страницы выпуска каждого пакета Intel. [mkl 2026.2.2](https://pypi.org/project/mkl/2026.2.2/#files) · [mkl-devel 2026.2.2](https://pypi.org/project/mkl-devel/2026.2.2/#files) · [mkl-include 2026.2.2](https://pypi.org/project/mkl-include/2026.2.2/#files)

### BLIS

Windows-проверка BLIS использует `generic`, LP64 и последовательный runtime. В режиме внешней установки сценарий находит заголовок, импортную библиотеку и DLL внутри указанного SDK. Тест сверяет ABI заголовка с ABI библиотеки, проверяет ISA и threading, затем вызывает тот же прямоугольный CBLAS GEMM с ведущим размером больше числа столбцов. Отдельные вызовы с намеренно несовместимыми требованиями должны завершиться диагностикой.

Режим исходной сборки использует архив BLIS 2.1 с закреплённым SHA-256. Нужны Clang, выбранный Windows SDK и установленные MSYS2 `bash` и `make`. Сценарий вызывает оболочку в фоновом процессе и сохраняет флаги, версию и журнал. `--package` упаковывает выбранную библиотеку в отдельном Conan-кеше и повторяет тот же CBLAS-тест. [Windows-сборка BLIS](https://github.com/flame/blis/blob/master/docs/FAQ.md) · [Релиз BLIS 2.1](https://github.com/flame/blis/releases/tag/2.1)

#### Примеры системной и исходной сборки

```powershell
python -B tests/qualification/verify_vendor_blas.py --vendor blis --vendor-root D:/SDKs/blis --isa generic --work build/q/blis-system
python -B tests/qualification/verify_vendor_blas.py --vendor blis --blis-source build/q/sources14/blis-2.1.tar.gz --msys2-root D:/Programming/SDKs/msys64 --package --work build/q/blis-source
```

### AMD AOCL

Выбранный для проверки SDK — AOCL 5.3 Windows x64 с AOCL-BLAS и AOCL-LAPACK. Локальной Windows-поставки обоих компонентов в проверенном окружении нет. Для совместного теста потребуются заголовки CBLAS и LAPACKE, импортные библиотеки и DLL одной поставки. Официальный установщик запрашивает принятие лицензии и выбор компонентов. [Состав поставки AMD](https://www.amd.com/en/developer/aocl/dense.html) · [Установка Windows-пакета](https://docs.amd.com/r/en-US/57404-AOCL-user-guide/Installing-a-Windows-Package)

### Reference LAPACK, CLAPACK и C++-обёртки

Сценарии берут архивы из `--archives` и сверяют их SHA-256 по списку в `tests/qualification/verify_numerical_sources.py`. Reference LAPACK 3.12.1 собирается с GCC и GFortran из указанного MSYS2. Выбран режим shared, LP64 и FP64. В таблице импортов проверены `libblis.4.dll` и `libgfortran-5.dll`. Клиент MSVC через C-интерфейс `LAPACKE_dgesv` получил решение (2, 3) с допуском 10⁻¹². Импортная библиотека создана из таблицы экспортов собранной LAPACKE DLL. [Reference LAPACK 3.12.1](https://github.com/Reference-LAPACK/lapack/releases/tag/v3.12.1)

CLAPACK 3.2.1 из архива Netlib собирается MSVC как C-библиотека с `f2c` и собственным BLAS. Клиент с LP64 проверил `dgesv_` и получил решение (2, 3) с допуском 10⁻¹². [CLAPACK](https://www.netlib.org/clapack/)

Отдельный сценарий собирает BLAS++ и LAPACK++ 2025.05.28 с одним провайдером oneMKL LP64 sequential. BLAS++ прошёл прямоугольный column-major GEMM, LAPACK++ решил систему через `gesv`. Windows-сборке BLAS++ нужен `__FUNCSIG__` для `__PRETTY_FUNCTION__`, а в исходник LAPACK++ `lartg.cc` добавляется прямой include `<complex>`. [BLAS++ 2025.05.28](https://github.com/icl-utk-edu/blaspp/releases/tag/v2025.05.28) · [LAPACK++ 2025.05.28](https://github.com/icl-utk-edu/lapackpp/releases/tag/v2025.05.28)

#### Примеры LAPACK и обёрток

```powershell
python -B tests/qualification/verify_lapack.py --case netlib --blis-root build/q/blis-source/sdk --mingw-root D:/Programming/SDKs/msys64/mingw64 --work build/q/netlib-qual
python -B tests/qualification/verify_lapack.py --case clapack --work build/q/clapack-qual
python -B tests/qualification/verify_lapack.py --case wrappers --onemkl-root build/q/mkl-lp64/sdk --work build/q/lapackpp-qual
```

## Математические зависимости и тесты

| Компонент | Сценарий Windows x64 |
|---|---|
| GLM 1.0.3 | Проверены column-major layout, поворот в радианах, направление поворота и глубина проекции RH/LH с интервалами NO/ZO. |
| Boost.Math 1.91.0 | `tgamma(0.5)` и `erf(1)` с допуском 10⁻¹⁴. |
| Boost.Multiprecision 1.91.0 | `cpp_dec_float_50` проверяет √2 с допуском 10⁻⁴⁸ и сохраняет 0,125 при вычитании величин порядка 10³⁰. |
| xtensor 0.27.1 | Broadcasting `[2,1,3] + [1,4,1] → [2,4,3]` с точной проверкой всех 24 элементов. |
| NLopt 2.11.0 | Встроенный SLSQP. Минимум квадратичной функции при `x + y ≤ 2` равен 0,5 в точке (0,5, 1,5), допуск 10⁻⁷. |
| Ipopt 3.14.19 | Windows x64 MSVC /MD из официального архива. Проверены тот же минимум и выбор MUMPS. В бинарной поставке присутствуют Intel Fortran и OpenMP runtime. |
| SUNDIALS 7.5.0 | ARKODE ERKStep решает `y′ = −2y` до `t=1`. Абсолютная ошибка относительно `exp(−2)` ограничена 10⁻⁸. |
| oneTBB 2023.1.0 | `global_control` и `task_arena` удерживают вложенные задачи в бюджете 1 или 2 активных исполнителей. |
| Taskflow 4.0.0 | Вложенные subflow проверены с теми же бюджетами. |
| MSVC OpenMP | Проверены две внешние нити, по одной внутренней нити при запрете вложения и по две при его включении. Импортируется `vcomp140.dll`. |
| C++20 `std::pmr` | Потребитель предоставляет ресурс. Возвращаемый из другого модуля вектор освобождает память тем же ресурсом с исходным размером и выравниванием. |

### Примеры математических и платформенных тестов

```powershell
python -B tests/qualification/verify_numerical_addons.py --prepare --probe glm --probe boost --probe xtensor --probe nlopt --probe sundials --work build/q/addons-math
python -B tests/qualification/verify_numerical_addons.py --prepare --probe onetbb --probe taskflow --probe platform --work build/q/addons-platform
python -B tests/qualification/verify_numerical_sources.py --case ipopt --work build/q/ipopt-qual
```

Опубликованный архив Ipopt с суффиксом `-win64-msvs2022-md.zip` проверяется по SHA-256. Проверка таблицы импортов подтверждает `coinmumps-3.dll`, а контрольная задача использует параметр `linear_solver=mumps`. [Архивы Ipopt 3.14.19](https://github.com/coin-or/Ipopt/releases/tag/releases%2F3.14.19)

### Автоматическое дифференцирование

CppAD 20260000.0 и autodiff 1.1.2 вычисляют градиент функции `x²y + sin(y)` в точке (2, 1). Для `CppAD::AD<double>` и `autodiff::dual` результат совпал с аналитическими значениями (4, 4,54030230587) с допуском 10⁻¹². Сценарий проверяет хеши исходников и собирает CppAD с отдельным CMake-префиксом. CMake-скрипту CppAD нужен pkgconf. [CppAD](https://github.com/coin-or/CppAD/tree/20260000.0) · [autodiff](https://github.com/autodiff/autodiff/releases/tag/v1.1.2)

#### Пример проверки производной

```powershell
python -B tests/qualification/verify_numerical_sources.py --case ad --pkg-config build/tools/pkgconf/3.0.11/mingw64/bin/pkgconf.exe --work build/q/ad-qual
```

### Enzyme

Проверка отложена до появления комплекта разработки, совпадающего с локальным LLVM 23.1.0, и собранного Windows-плагина. Установленный комплект содержит clang-cl. `opt.exe` и `LLVMConfig.cmake` в нём отсутствуют. Условие приёмки — контрольная производная тем же компилятором и плагином с подтверждённым ABI LLVM. [Сборка Enzyme](https://enzyme.mit.edu/Installation/)

### Аллокаторы

В однопоточном сценарии 32 батча по 16 384 блока размером от 24 до 376 байт. У базового CRT основное время прошло в фазах выделения и освобождения. Сравнение использует Windows x64, MSVC 14.52, Release /MD, семь чередующихся повторов и сверку контрольной суммы чтения. Каждый вариант освобождает память тем же аллокатором. У mimalloc отключены большие страницы. Таблица отражает медианы одного локального прогона.

| Аллокатор | Выделение, мс | Обращение, мс | Освобождение, мс |
|---|---:|---:|---:|
| CRT | 54,153 | 3,275 | 23,195 |
| mimalloc 3.5.1 | 4,145 | 3,552 | 2,401 |
| jemalloc 5.4.0 | 10,013 | 4,754 | 7,639 |

#### Пример измерения аллокаторов

```powershell
python -B tests/qualification/verify_numerical_addons.py --prepare --probe allocators --work build/q/allocators
```

## Ограничения

Квалификация относится к конкретному ABI, набору DLL, компилятору и проверенным численным операциям. AOCL и Enzyme требуют указанной в их разделах среды. Результаты замеров аллокаторов относятся к одному потоку и проверенному распределению размеров.
