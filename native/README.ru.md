# Сборка нативных библиотек SimplyFive Light

[English](README.md) · [Лицензии](LICENSES.md) · [Происхождение релиза](releases/1.5.0.json)

Здесь находятся исходники **lodgen_core** — библиотеки обработки геометрии
SimplyFive — и её зависимости xatlas и Eigen.

**meshoptimizer** развивается в [своём репозитории](https://github.com/zeux/meshoptimizer).
Его исходники здесь не хранятся. CMake скачивает закреплённую версию в каталог
сборки, сверяет SHA-256 и собирает её вместе с lodgen_core. Репозиторий Pro,
токен GitHub и установка Python-пакетов не нужны.

Заранее нужны компилятор C++, **CMake 3.20+** и **Python 3.9+**. Blender 4.2+
нужен только для дополнительной проверки. Команды выполняются из корня
репозитория — папки с `native/` и `SimplyFiveLight/`. Подходит и распакованный
архив исходников.

## Что находится внутри

| Библиотека | Исходники | Назначение |
| --- | --- | --- |
| `lodgen_meshopt` | meshoptimizer 1.3, скачивается из закреплённого коммита upstream | Упрощение, атрибуты поверхности, нормали, порядок данных для GPU |
| `lodgen_core` | Наш `lodgen_core/`, закреплённый xatlas и Eigen 3.4.0 | Нативные геометрические операции для Light и Pro |

Опубликован полный исходник общей библиотеки, включая функции, которые Light
не вызывает. Интерфейс, сценарии работы и доступность функций остаются в Python
аддона. Python-модулей Pro здесь нет. `sources.lock.json` содержит адреса
источников, коммиты и SHA-256 архивов и каждого исходного файла.
Сторонние файлы не изменены; включены необходимые каталоги исходников/заголовков,
лицензии и README, без остальных материалов upstream-проектов.

## Сборка без скачивания meshoptimizer

Для первой конфигурации нужна сеть. Следующие сборки используют скачанную копию
из `build/native/_deps/`. Для работы без сети заранее скачайте и распакуйте архив,
указанный в `sources.lock.json`, и добавьте к команде конфигурации своей платформы:

```text
-DSF_MESHOPT_SOURCE_DIR="/путь/к/meshoptimizer"
```

Укажите папку с `src/meshoptimizer.h`. Перед компиляцией CMake сверяет хеши
исходников и объявления функций Light. Команда `python native/check_sources.py`
проверяет исходники из репозитория; параметр
`--meshoptimizer-source /путь/к/meshoptimizer` добавляет проверку внешней копии.

## Windows x64

При клонировании в Windows сохраните исходные окончания строк, чтобы совпали контрольные суммы SHA-256:

```text
git clone --config core.autocrlf=false https://github.com/zloy-pingvin/SimplyFive-Light.git
cd SimplyFive-Light
```

Установите Visual Studio Build Tools либо Visual Studio с компонентами
**«Разработка классических приложений на C++»**, Windows SDK и CMake.
Откройте **x64 Native Tools Command Prompt** или **Developer PowerShell**,
в которой доступны `cmake`, `ctest` и `python`.

```text
python native/check_sources.py
cmake -S native -B build/native -A x64
cmake --build build/native --config Release --parallel 2
ctest --test-dir build/native -C Release --output-on-failure
python native/tests/verify_platform.py --lib-dir build/native/lib/Release
```

Последняя проверка использует `dumpbin` из окружения Visual Studio.
Для core сохраняется статический runtime C++ (`/MT`), для meshoptimizer —
динамический (`/MD`), как у комплектных библиотек. В обоих включён `NDEBUG`.

## Linux x64

После установки GCC, CMake и Python:

```sh
python3 native/check_sources.py
cmake -S native -B build/native -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel 2
ctest --test-dir build/native --output-on-failure
```

Такая сборка может требовать glibc вашей системы. Для распространения используйте
`manylinux_2_28_x86_64`. Из корня репозитория, с установленным Docker:

```sh
docker run --rm -v "$PWD:/work" -w /work \
  quay.io/pypa/manylinux_2_28_x86_64 bash -lc '
    export PATH=/opt/python/cp311-cp311/bin:$PATH
    python -m pip install "cmake>=4.1,<5"
    cmake -S native -B build/native-linux -DCMAKE_BUILD_TYPE=Release &&
    cmake --build build/native-linux --parallel 2 &&
    ctest --test-dir build/native-linux --output-on-failure &&
    python native/tests/verify_platform.py --lib-dir build/native-linux/lib/Release
  '
```

Для загрузки контейнера, инструментов и первой копии meshoptimizer нужна сеть.
С заранее скачанной копией можно работать без сети, как описано выше. Проверка отклоняет требования GLIBC выше 2.28 и внешние зависимости
libstdc++/libgcc_s.

## macOS: Apple Silicon и Intel

Установите Xcode Command Line Tools, CMake и Python. По умолчанию получатся
универсальные библиотеки `arm64` + `x86_64` с целевой версией macOS 11.2:

```sh
python3 native/check_sources.py
cmake -S native -B build/native -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel 2
ctest --test-dir build/native --output-on-failure
python3 native/tests/verify_platform.py --lib-dir build/native/lib/Release
```

Проверяются экспорты и минимальная версия macOS для обеих архитектур.
CTest запускает код только архитектуры текущего компьютера.

## Результат и проверки

В `build/native/lib/Release/` появятся две библиотеки `.dll`, `.so` или `.dylib`,
`meshopt_flags.json`, `build-info.json` и `SHA256SUMS.txt`. Сборка не заменяет
файлы установленного аддона. Для другой платформы или компилятора используйте
отдельный каталог сборки.

Перед компиляцией проверяются исходники, все 12 C-сигнатур meshoptimizer и
13 значений флагов. CTest проверяет 37 экспортов core, четыре версии ABI,
12 экспортов meshoptimizer и реальное упрощение процедурной сетки.

Проверка в отдельном Blender, использующая **только собранные вами библиотеки**:

```text
python native/tests/run_blender.py --blender "/путь/к/blender" --lib-dir build/native/lib/Release --out build/native/blender-check
```

В Windows укажите полный путь к `blender.exe`, в macOS —
`/Applications/Blender.app/Contents/MacOS/Blender`. Тест создаёт временную копию
аддона и свою сцену. Проверяются нативные операции против Python-эталонов,
режимы качества, UV, маска важности из группы вершин, нормали, Together и
повторная загрузка. Пользовательские сцены и Preferences не сохраняются.
Логи и JSON-отчёты остаются в `--out`.

Дополнительный параметр `--compare-bundled` запускает также комплектные
библиотеки и сравнивает геометрию, нормали, UV и веса. Этот режим намеренно
исполняет готовые DLL/SO/DYLIB и требует их наличия в `SimplyFiveLight/`.
В отдельном архиве исходников готовых библиотек нет.

`build-info.json` фиксирует компилятор, конфигурацию, рецепт и хеши исходников.
Хеш самостоятельной сборки может отличаться из-за версии компилятора и
инструментов. Побайтовое совпадение с выпущенной библиотекой не обещается.
В `releases/1.5.0.json` записаны хеши именно комплектных файлов.

## Как поставить свою сборку

1. Полностью закройте Blender.
2. Найдите каталог установленного аддона с `__init__.py`. Сохраните резервную
   копию двух библиотек и `meshopt_flags.json`.
3. Скопируйте туда две библиотеки для своей ОС и `meshopt_flags.json` из
   результата сборки. Сохраняйте имена `lodgen_*`.
4. Откройте Blender и включите Light. Сохраните отчёт сборки рядом с резервной копией.

## Изменение исходников

Для намеренной правки исходников добавьте к настройке CMake
`-DSF_VERIFY_SOURCES=OFF`. Проверка C-сигнатур и флагов продолжит работать;
изменённые файлы попадут в `build-info.json`. Не перезаписывайте релизный lock-файл
только ради подавления ошибки. Сохраняйте настройки точности, ABI и `NDEBUG`.

Отдельный архив исходников создаётся командой:

```text
python native/package_sources.py --out SimplyFiveLight-native-sources-1.5.0.zip
```

В нём будут `native/`, лицензии и исходники Light на Python, нужные для проверок.
Скомпилированные библиотеки не включаются. Установочный ZIP аддона остаётся отдельным.

Исходники meshoptimizer в этот архив не входят: CMake берёт их из официального
репозитория или из папки, указанной через `SF_MESHOPT_SOURCE_DIR`.
