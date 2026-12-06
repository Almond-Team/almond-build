# Воспроизведение тестов в Debian 12 под QEMU

## Введение

Linux-проверки можно выполнить на Windows x64 в двух гостевых системах Debian. Скрипты запускаются внутри гостя и проверяют реальные ELF-бинарники и Linux runtime. QEMU TCG эмулирует процессор программно, поэтому этим способом можно запустить AArch64 на машине x86‑64. Это стенд для квалификационных примеров. Подготовка общего Linux workspace для продуктов Almond описана как отдельная задача. [Санитайзеры и проверенные версии](../guides/instrumentation.md#квалификация-санитайзеров-на-linux) · [Открытые проверки](../qualification/open-qualification.md)

## Конфигурации гостя

| Гость | Что проверяется | Инструменты в проверенном прогоне |
| --- | --- | --- |
| Debian 12 x86‑64 | Conan-пакеты MSan, TSan и LSan, отдельные DFSan и TySan, CPU-симуляция CodSpeed | Clang и compiler-rt 22.1.8, Conan 2.34.0, GCC 12, CodSpeed 5.8.1 |
| Debian 12 AArch64 | HWASan и отчёт `tag-mismatch` | Ядро Linux 6.1 с tagged-address ABI, Clang, compiler-rt и LLD 16.0.6 |

## Воспроизведение

Подготовьте образ и отдельный диск гостя, передайте файлы примера, установите требуемый тулчейн и сохраните журналы из гостя после прогона.

### Подготовка на Windows

Из корня репозитория подготовьте QEMU для Windows с `qemu-img.exe`, `qemu-system-x86_64.exe`, `qemu-system-aarch64.exe` и прошивкой `share/edk2-aarch64-code.fd`. В проверенном прогоне использовался распакованный QEMU 11.1.0 в `build/tools/qemu/20260811/bin`. Ниже этот путь указан как пример. Для другой установки замените значение `$qemu`. Понадобятся Python 3 и клиент OpenSSH Windows с `ssh.exe`, `ssh-keygen.exe` и `scp.exe`. [Загрузки QEMU](https://www.qemu.org/download/#windows)

Из каталога Debian Bookworm загрузите `debian-12-genericcloud-amd64.qcow2`, `debian-12-genericcloud-arm64.qcow2` и соответствующий `SHA512SUMS`. Сохраните их в `build/tools/linux-qualification/debian12/`. Для повторения прогона с тем же ядром храните исходные образы вместе с их контрольными суммами. Каталог `latest` обновляется. [Образы Debian 12](https://cloud.debian.org/images/cloud/bookworm/latest/)

#### Создание гостя

Выберите `amd64` или `arm64` и новый каталог для диска гостя. Базовый образ будет использован для чтения, изменения запишутся в отдельный `qcow2`.

```powershell
$repo = (Get-Location).Path
$arch = 'amd64'
$python = (Get-Command python.exe).Source
$qemu = (Resolve-Path 'build/tools/qemu/20260811/bin').Path
$assets = (Resolve-Path 'build/tools/linux-qualification/debian12').Path
$vm = Join-Path $repo "build/q/debian-$arch"
$port = if ($arch -eq 'arm64') { 2223 } else { 2222 }
$name = "debian-12-genericcloud-$arch.qcow2"
$base = Join-Path $assets $name
$pattern = '^(?<hash>[0-9a-f]{128})\s+\*?' + [regex]::Escape($name) + '$'
$checksum = Select-String -LiteralPath (Join-Path $assets 'SHA512SUMS') -Pattern $pattern
if (!$checksum -or (Get-FileHash -LiteralPath $base -Algorithm SHA512).Hash -ne $checksum.Matches[0].Groups['hash'].Value) {
    throw "SHA-512 mismatch for $name"
}

$disk = Join-Path $vm 'guest.qcow2'
if (Test-Path -LiteralPath $disk) { throw "Choose a fresh VM directory instead of $vm" }
New-Item -ItemType Directory -Force -Path $vm | Out-Null
& "$qemu/qemu-img.exe" create -f qcow2 -F qcow2 -b $base $disk
if ($LASTEXITCODE) { throw 'QEMU disk creation failed' }
& "$qemu/qemu-img.exe" resize $disk 12G
if ($LASTEXITCODE) { throw 'QEMU disk resize failed' }

& $python -m pip download --only-binary=:all: --no-deps --dest $assets 'pycdlib==1.14.0'
if ($LASTEXITCODE) { throw 'Could not prepare pycdlib' }
```

Для входа по SSH создайте отдельный ключ и диск NoCloud. В него попадёт открытый ключ. Закрытый ключ останется в каталоге гостя на Windows. Внутри гостя cloud-init создаст пользователя `qualification` с правами `sudo` для подготовки тестов. [cloud-init NoCloud](https://docs.cloud-init.io/en/latest/reference/datasources/nocloud.html)

```powershell
@'
import io
import os
import subprocess
import sys
from pathlib import Path

assets, vm = map(Path, sys.argv[1:])
sys.path.insert(0, str(next(assets.glob("pycdlib-1.14.0-*.whl"))))
import pycdlib

key = vm / "identity"
ssh_keygen = Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh-keygen.exe"
subprocess.run([ssh_keygen, "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
public = key.with_suffix(".pub").read_text(encoding="utf-8").strip()
user_data = f"""#cloud-config
users:
  - name: qualification
    lock_passwd: true
    sudo: ["ALL=(ALL) NOPASSWD:ALL"]
    shell: /bin/bash
    ssh_authorized_keys:
      - {public}
disable_root: true
ssh_pwauth: false
"""
cd = pycdlib.PyCdlib()
cd.new(interchange_level=3, joliet=3, rock_ridge="1.09", vol_ident="CIDATA")
for iso_name, name, payload in (
    ("META", "meta-data", f"instance-id: {vm.name}\nlocal-hostname: almond-qualification\n"),
    ("USER", "user-data", user_data),
):
    data = payload.encode("utf-8")
    cd.add_fp(io.BytesIO(data), len(data), f"/{iso_name}.;1", rr_name=name, joliet_path=f"/{name}")
cd.write(vm / "seed.iso")
cd.close()
'@ | & $python -B - $assets $vm
if ($LASTEXITCODE) { throw 'NoCloud seed creation failed' }
```

#### Запуск и передача исходников

Используйте свободный порт на loopback. Следующая команда занимает свою консоль до выключения Debian. Подключайте диск NoCloud как второй VirtIO-диск. В проверенных cloud-образах этот вариант позволил cloud-init прочитать конфигурацию при первой загрузке.

```powershell
if ($arch -eq 'arm64') {
    $emulator = "$qemu/qemu-system-aarch64.exe"
    $machine = @('-machine', 'virt', '-bios', "$qemu/share/edk2-aarch64-code.fd")
    $memory = '1024'
} else {
    $emulator = "$qemu/qemu-system-x86_64.exe"
    $machine = @('-machine', 'q35')
    $memory = '2560'
}

& $emulator @machine -L "$qemu/share" -accel 'tcg,thread=multi' -cpu max -m $memory -smp 3 `
    -display none -monitor none -serial "file:$vm/serial.log" -no-reboot `
    -drive "file=$disk,if=virtio,format=qcow2" `
    -drive "file=$vm/seed.iso,if=virtio,format=raw,readonly=on" `
    -netdev "user,id=net,hostfwd=tcp:127.0.0.1:$port-:22" -device 'virtio-net-pci,netdev=net'
```

Во второй консоли из корня репозитория задайте тот же каталог и порт. Сначала дождитесь SSH и завершения cloud-init. Затем перенесите только исходники проверок и их вспомогательные модули.

```powershell
$vm = Join-Path $PWD 'build/q/debian-amd64'
$port = 2222
$guest = 'qualification@127.0.0.1'
$ssh = @('-i', "$vm/identity", '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
    '-o', 'StrictHostKeyChecking=accept-new', '-o', "UserKnownHostsFile=$vm/known_hosts")

& ssh.exe @ssh -p $port $guest 'cloud-init status --wait && uname -m'
if ($LASTEXITCODE) { throw 'Wait for the guest to finish booting and check serial.log' }

& tar.exe -cf "$vm/fixture.tar" LICENSE NOTICE LICENSES src/almond_build `
    tests/qualification/verify_linux_sanitizers.py tests/qualification/verify_linux_extended_sanitizers.py `
    examples/qualification/instrumentation/linux examples/qualification/simd `
    examples/qualification/benchmarking/codspeed_probe.cpp
if ($LASTEXITCODE) { throw 'Fixture archive creation failed' }
& scp.exe @ssh -P $port "$vm/fixture.tar" "${guest}:fixture.tar"
if ($LASTEXITCODE) { throw 'Fixture upload failed' }
& ssh.exe @ssh -p $port $guest 'mkdir -p fixture && tar -xf fixture.tar -C fixture'
if ($LASTEXITCODE) { throw 'Fixture extraction failed' }
& ssh.exe @ssh -p $port $guest
```

### Подготовка инструментов внутри гостя

В x86‑64 госте установите базовый toolchain, Clang 22 из репозитория LLVM для Bookworm и соответствующий compiler-rt. В проверенном прогоне пакеты LLVM пришли из ветки `llvm-toolchain-bookworm-22`. Для этого шага нужен доступ к репозиториям Debian, LLVM и PyPI из гостя. [Пакеты LLVM для Debian](https://apt.llvm.org/)

```bash
sudo apt-get update
sudo apt-get install -y build-essential binutils python3-venv ca-certificates curl
sudo install -d -m 0755 /etc/apt/keyrings
curl -fsSLo "$HOME/llvm-repository.asc" https://apt.llvm.org/llvm-snapshot.gpg.key
sudo install -m 0644 "$HOME/llvm-repository.asc" /etc/apt/keyrings/llvm.asc
echo 'deb [signed-by=/etc/apt/keyrings/llvm.asc] https://apt.llvm.org/bookworm/ llvm-toolchain-bookworm-22 main' |
    sudo tee /etc/apt/sources.list.d/llvm-22.list
sudo apt-get update
sudo apt-get install -y clang-22 libclang-rt-22-dev
python3 -m venv "$HOME/conan-lab"
"$HOME/conan-lab/bin/python" -m pip install 'conan==2.34.0'
```

В AArch64 госте достаточно пакетов Debian 12.

```bash
sudo apt-get update
sudo apt-get install -y g++ python3 clang-16 libclang-rt-16-dev lld-16 llvm-16
```

### Запуск тестов

Выполняйте команды из `~/fixture`. На x86‑64 запустите проверки Conan-пакетов и двух отдельных runtime. Используйте свежие каталоги `--work` для результатов.

```bash
cd "$HOME/fixture"
"$HOME/conan-lab/bin/python" -B tests/qualification/verify_linux_sanitizers.py \
    --clang clang++-22 --work "$HOME/results-packages"
python3 -B tests/qualification/verify_linux_extended_sanitizers.py \
    --clang clang++-22 --mode dataflow --mode type --work "$HOME/results-extended"
```

Первая команда экспортирует тестовый Conan-рецепт в локальный кеш проверки. Она требует отсутствие нужного пакета до сборки, проверяет повторную установку с `--build=never`, читает экспорт C ABI через `readelf` и отдельно запускает чистый и диагностический сценарии. Вторая команда фиксирует архивы compiler-rt и ожидаемый результат DFSan и TySan.

В AArch64 госте выполните отдельную проверку HWASan с явно выбранным LLD. В отчёте сохраняются версия линковщика и хеш использованного runtime.

```bash
cd "$HOME/fixture"
python3 -B tests/qualification/verify_linux_extended_sanitizers.py --clang clang++-16 --linker ld.lld-16 \
    --mode hwaddress --work "$HOME/results-hwasan"
```

Для CodSpeed подготовьте Linux x86‑64 runner 5.8.1 внутри первого гостя. Запуск из руководства по бенчмаркам собирает пример через GCC, один раз подготавливает CPU-симуляцию и выполняет контрольный прогон без сети и отправки результатов. Проверьте `codspeed_checksum=87392256` и ненулевой счётчик инструкций в Callgrind-профиле с символом `scalar`. [Релиз CodSpeed Runner 5.8.1](https://github.com/CodSpeedHQ/codspeed/releases/tag/v5.8.1) · [Команда локального запуска](../guides/benchmarking.md#codspeed-на-c-примере)

### Сохранение результатов

Скопируйте `linux-sanitizers.json` и `extended-sanitizers.json` на Windows вместе с журналами контрольных запусков. Например, для x86‑64 гостя выполните во второй консоли следующие команды с теми же `$ssh`, `$port` и `$guest`.

```powershell
& ssh.exe @ssh -p $port $guest 'tar -czf qualification-results.tar.gz results-packages/linux-sanitizers.json results-packages/*/*.log results-extended'
if ($LASTEXITCODE) { throw 'Could not archive guest reports' }
& scp.exe @ssh -P $port "${guest}:qualification-results.tar.gz" $vm
if ($LASTEXITCODE) { throw 'Could not copy guest reports' }
& ssh.exe @ssh -p $port $guest 'sudo -n poweroff'
```

Для AArch64 в архив положите `results-hwasan/`. Для CodSpeed сохраните каталог `codspeed-profile/` и вывод процесса. Чтобы установить причину сбоя загрузки, посмотрите `serial.log` на Windows. Для сбоя санитайзера сопоставьте `build.log`, `clean.log` и `diagnostic.log` с выбранным компилятором и runtime.

## Ограничения

TCG проверяет выполнение тестовых ELF-программ в выбранном госте. Измерения времени под эмуляцией относятся к этой среде. Для HWASan нужны AArch64, поддержка tagged-address ABI и указанный LLD. Рабочая среда Linux для продуктов Almond остаётся отдельной задачей. [Условия завершения](../qualification/open-qualification.md#интеграции-продуктов-и-платформы)
