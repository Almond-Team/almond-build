# Квалификация Vulkan и GPU-провайдеров на Windows x64

## Среда и объём проверки

Проверки используют самостоятельные примеры и профиль MSVC C++20 Release /MD. Поддержка фиксируется для конкретной операции, API, SDK, устройства, драйвера и нативной ОС. В отчёте компиляция и выполнение записаны раздельно.

## Запуск с Conan DLL из Bazel solution

### Пример проверки решения

Сценарии исходного прогона сохранены в истории Git. [verify_bazel_dll_solution.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_bazel_dll_solution.py)

Сценарий использует подготовленный Conan-кеш Windows x64 с OpenBLAS из [примера BLAS](../guides/cpu-numerical-backends.md) и Visual Studio с C++ и MSBuild. Генератор `.sln` берёт каталоги DLL из runfiles сконфигурированной Bazel-цели и добавляет их в окружение отладчика. Он учитывает каталоги диагностики, явные каталоги пользователя и унаследованный `PATH`.

### Результаты запуска

`solution.json` сравнивает запуск из Bazel CLI и стартового проекта Visual Studio. Оба режима получили `19,22,43,50` и загрузили OpenBLAS DLL, хеш которой совпал с файлом установленного Conan-пакета. GUID и возраст PDB сверены с записью CodeView в EXE.

## Устройство и численные операции

| Операция | SDK и API | Нативный результат |
|---|---|---|
| Поэлементное `uint32`-умножение со сложением, 257 элементов | Vulkan SDK 1.3.283.0, SPIR-V для Vulkan 1.2 | Совпадение всех элементов на Intel UHD, `8086:46A3`, драйвер 101.7092 |
| Строчный SGEMM `2×3 · 3×4` с ведущими размерами `4,5,6` | CLBlast 1.7.0 из Conan Center, Intel OpenCL 3.0 NEO | Нулевая погрешность при допуске 10⁻⁴ и сохранённых промежутках в буфере, драйвер 32.0.101.7092 |
| In-place forward C2C FFT, 64 комплексных значения FP32 | VkFFT 1.3.4, Vulkan SDK 1.3.283.0 | Максимальная абсолютная ошибка 1,74·10⁻⁶ при допуске 2·10⁻⁴ на том же Intel UHD |
| Запрос отсутствующего Vulkan-устройства с vendor ID `0xffff` | Тот же уже скомпилированный EXE | Код 3 и сообщение об отсутствии аппаратной compute-очереди. Выбранная политика — явный отказ |

Устройство сообщило Vulkan 1.4.323. Системный загрузчик загружен из `System32/vulkan-1.dll` и сообщает 1.4.313. Тест использует Vulkan 1.2 и сохраняет версии заголовков, загрузчика и драйвера по отдельности.

## Сборка шейдеров и синхронизация

Slang — основной язык Vulkan-примеров. `slangc` генерирует SPIR-V 1.5 напрямую, а отдельный `spirv-val` проверяет артефакт для Vulkan 1.2. Сборка фиксирует параметры, хеши инструментов и входов. [Параметры Slang для SPIR-V](https://docs.shader-slang.org/en/stable/external/slang/docs/command-line-slangc-reference.html)

### Пример компиляции Slang

Сценарии исходного прогона сохранены в истории Git. [shaders.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/scripts/shaders.py), [verify_vulkan.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_vulkan.py)

`prepare` помещает закреплённый Slang 2026.23 и его DLL в кеш проекта после проверки SHA-256. `prepare --offline` проверяет доступность закреплённого комплекта без скачивания. При компиляции приоритет имеет явно заданный `--slangc`, затем проверенный кеш, выбранный Vulkan SDK и `PATH`. `--vulkan-sdk` переопределяет `VULKAN_SDK`, `--spirv-val` выбирает отдельный валидатор. Явный `--dxc` включает существующий HLSL-пример для проверки совместимости.

Два независимых шейдера импортируют свои копии модуля `workload_math.slang`. Компилятор записывает список зависимостей. Повторный запуск переиспользует SPIR-V с теми же входами, а правка импортированного модуля пересобирает и валидирует только его потребителя. Нативный прогон сравнивает оба результата с CPU-эталоном. Прогоны RenderDoc и Tracy Vulkan используют тот же компилятор по умолчанию.

В Vulkan-вычислении два раздельных storage buffer содержат плотно размещённые `uint32_t`. CPU заполняет вход и делает запись видимой устройству. После записи GPU выходной barrier переводит данные в область видимости CPU. Чтение выполняется после fence с invalidate отображённой памяти. VkFFT использует один 512-байтовый storage buffer с чередующимися действительными и мнимыми компонентами FP32. Форма, синхронизация и формат буферов входят в контракт тестовых операций.

На очереди 0 валидны 36 бит таймстемпа, период составляет около 52,0833 нс. Для Vulkan Compute и VkFFT отчёты сохраняют пару меток, число тиков с учётом разрядности, GPU-интервал, длительность вызова `vkQueueSubmit`, ожидание fence и измерения записи и чтения на CPU. В CLBlast записано профилируемое событие, возвращённое SGEMM, и отдельные события копирования. [Vulkan timestamp queries](https://docs.vulkan.org/samples/latest/samples/api/timestamp_queries/README.html)

## Диагностические артефакты

### Команды проверки Vulkan и RenderDoc

Сценарии исходного прогона сохранены в истории Git. [verify_vulkan.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_vulkan.py), [verify_renderdoc.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_renderdoc.py)

### Отчёты и захваты

`vulkan.json` сохраняет результат примера, измерения, проверку отказа при отсутствии устройства и работу VMA. Тест VMA наблюдает две живые аллокации во время вычисления и ноль после освобождения. Khronos Validation Layers включены отдельным запуском. `validation.log` разделяет сообщения загрузчика и validation, результат операции записывается отдельными полями. На проверенной машине загрузчик сообщал о двух недоступных JSON сторонних слоёв.

RenderDoc 1.42 захватывает один headless dispatch. `renderdoc.json` содержит версию инструмента, хеш RDC и результат открытия захвата. При экспорте RDC в XML проверены `vkCmdDispatch`, `AlmondInput` и `AlmondOutput`. Исполняемый файл RenderDoc ищется в явно указанной установке либо в `PATH`. Сценарий также проверяет сообщение при указании отсутствующего исполняемого файла. [RenderDoc Application API](https://github.com/baldurk/renderdoc/blob/v1.42/renderdoc/api/app/renderdoc_app.h)

### Зоны Tracy Vulkan

Соберите `tracy-capture` и `inspect-tracy-gpu` из каталога `examples/profiling/tracy` с `ALMOND_TRACY_VULKAN_TOOLS=ON` и исходниками Tracy 0.14.1 в `TRACY_SOURCE`. `--tracy-graph` принимает JSON разрешённого Conan-графа со статическим TracyClient 0.14.1, где включены `enable`, `on_demand` и `only_localhost`. Такой граф используется в [профилировочном примере Tracy](../guides/profiling.md#tracy).

Сценарии исходного прогона сохранены в истории Git. [verify_tracy_vulkan.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_tracy_vulkan.py)

Чтение `.tracy` подтвердило один именованный кадр, одну CPU-зону и одну GPU-зону. Интервал записи GPU-команды на CPU вложен в CPU-зону кадра. Зона GPU измерена отдельно. `tracy-vulkan.json` связывает интервалы, Conan-пакет, EXE, PDB и хеш трассы.

### Системная трасса GPUView

Открывайте сохранённый ETL обычным запуском GPUView. На WPT 10.0.26100.6901 этот режим показал аппаратную очередь Intel UHD и дорожки планировщика CPU, а также создал `GuidStats.txt` с событиями `QueuePacket` и системными событиями NT. Проверены и трасса встроенного профиля WPR `GPU`, и трасса штатного профиля GPUView. [Запуск GPUView](https://learn.microsoft.com/en-us/windows-hardware/drivers/display/using-gpuview)

В исследованной установке отдельный режим `-Stats` завершился с кодом 1 до записи отчёта. Наблюдавшийся `0x80070006` соответствует `E_HANDLE`. Трасса загрузки зафиксировала отображение `perfcore.dll`, `perf_nt.dll` и `perf_dx.dll` в адресное пространство процесса. Открытие того же ETL без ключа `-Stats` завершило обработку. [Значения HRESULT Windows](https://learn.microsoft.com/en-us/windows/win32/seccrypto/common-hresult-values)

```powershell
$wpt = 'C:/Program Files (x86)/Windows Kits/10/Windows Performance Toolkit'
$trace = (Resolve-Path 'build/q/gv1512-wprp/Merged.etl').Path
$savedPath = $env:PATH
Push-Location (Split-Path -Parent $trace)
try {
    $env:PATH = "$wpt;$savedPath"
    & "$wpt/gpuview/GPUView.exe" $trace
} finally {
    $env:PATH = $savedPath
    Pop-Location
}
```

Для контрольной записи WPR использовал поставляемый WPT профиль `gpuview/log.wprp!GPUView.Light` и уникальное имя сессии. После остановки список активных сборщиков совпал с исходным. `xperf -a dumper` сопоставил 51 событие `Context` или `QueuePacket` с тремя PID примера `probe.exe`, выполнившего Slang-шейдер. [Именованные сессии WPR](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/wpr-command-line-options#instancename) · [Действие xperf dumper](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/dumper)

## Поставки численных провайдеров

### Команды проверки CLBlast и VkFFT

Сценарии исходного прогона сохранены в истории Git. [verify_clblast.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_clblast.py), [verify_vkfft.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_vkfft.py)

### Результаты поставки

Для CLBlast проверен рецепт 1.7.0 и точный Windows MSVC /MD `package_id` `627926668cc96fb0adb2ff6c436e2b70adc96e29`. Для этого ключа потребовалась исходная сборка. Lock-файл закрепляет CLBlast и компоненты OpenCL. При статическом Khronos ICD loader тест явно связывает системные `advapi32.lib` и `ole32.lib` для Windows API. [Рецепт CLBlast](https://conan.io/center/recipes/clblast)

Сценарий VkFFT принимает закреплённый архив v1.3.4, проверяет SHA-256 и использует glslang из выбранного Vulkan SDK. `vkfft.json` содержит 64 комплексных входа, результата и значения CPU DFT, формат буфера, допуск и интервалы на GPU и CPU. [Исходники VkFFT v1.3.4](https://github.com/DTolm/VkFFT/tree/v1.3.4)

## Границы локальной квалификации

В нативном окружении обнаружена Intel UHD. Задачи 15.10 и 15.11 требуют соответственно NVIDIA и AMD. CUDA в 16.3–16.7, вычислительные сценарии ROCm в 16.9–16.11, MAGMA 16.13 и CUTLASS 16.14 требуют подходящего устройства и совместимого вендорского SDK.

### Обнаружение HIP SDK и TheRock

Проверка 16.8 показывает отдельно Windows и драйверы адаптеров, компилятор, заголовок, импортную библиотеку, runtime DLL, библиотеки математики и результат `hipInfo`. Явный `--hip-root` имеет приоритет над `HIP_PATH`, `ROCM_PATH` и версионными каталогами `Program Files/AMD/ROCm`.

Сценарии исходного прогона сохранены в истории Git. [verify_hip_sdk.py](https://github.com/Almond-Team/almond-build/blob/a3329db18a802848a2458ce70d77ef2ae3a33528/tests/qualification/verify_hip_sdk.py)

В системном поиске SDK отсутствовал. При указании распакованного `rocm_sdk_core` 7.2.1 проверка нашла `hip_runtime.h`, `amdhip64.lib` и `amdhip64_7.dll`. AMD Clang показал версию 22.0.0git. `hipInfo` загрузил runtime и вернул HIP 100 об отсутствии подходящего устройства. SHA-256 использованного Windows x64 wheel — `f68989d48df71cbfc3cb68bf705dc37c0f56e9666feddb59a1a0f5ff7539fe1c`. [Поставка TheRock 7.2.1](https://repo.radeon.com/rocm/windows/rocm-rel-7.2.1/) · [Требования HIP SDK](https://rocm.docs.amd.com/projects/install-on-windows/en/latest/reference/system-requirements.html)

Для oneMath 16.12 оценена комбинация Windows 11 x64, Intel GPU, Intel DPC++ и oneMKL SYCL BLAS. Матрица oneMath перечисляет Intel Arc A-Series и Data Center GPU Max среди поддерживаемых ускорителей. Наблюдавшаяся Intel UHD `46A3` в этом списке отсутствует. Intel DPC++ и библиотечная часть oneMKL SYCL для выбранного бэкенда в проверенных установках также не обнаружены. Для этой комбинации сохранена оценка доступности компонента. [Матрица поддержки oneMath](https://github.com/uxlfoundation/oneMath#supported-configurations)
