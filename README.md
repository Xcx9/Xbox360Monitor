<p align="center">
  <img src="ui/xbox360monitor.svg" width="82" alt="">
</p>

<h1 align="center">Xbox 360 Monitor</h1>

<p align="center">
  Температуры Xbox 360 в реальном времени, статистика игр и резервные копии сохранений на ПК.
</p>

<p align="center">
  <a href="https://github.com/Xcx9/Xbox360Monitor/releases/latest"><img alt="Последний релиз" src="https://img.shields.io/github/v/release/Xcx9/Xbox360Monitor?style=flat-square&amp;color=22865a&amp;label=release"></a>
  <a href="https://github.com/Xcx9/Xbox360Monitor/actions/workflows/build.yml"><img alt="Тесты на Linux и Windows" src="https://github.com/Xcx9/Xbox360Monitor/actions/workflows/build.yml/badge.svg?branch=main"></a>
  <img alt="Windows x64 и Linux" src="https://img.shields.io/badge/Windows_x64_%C2%B7_Linux-263442?style=flat-square">
</p>

<p align="center">
  <a href="https://github.com/Xcx9/Xbox360Monitor/releases/latest"><strong>Скачать для Windows</strong></a> ·
  <a href="#linux">Установить на Linux</a> ·
  <a href="docs/guide.md">Руководство</a> ·
  <a href="https://github.com/Xcx9/Xbox360Monitor/issues">Сообщить об ошибке</a>
</p>

![График температур CPU, GPU, EDRAM и материнской платы за пять минут](docs/preview.png)

## Возможности

**Наблюдай за консолью во время игры.** Монитор показывает четыре датчика и целевое значение вентилятора. Если игра зависла, нажми **Отметить сбой**. Позже можно открыть этот момент на графике и посмотреть, как менялась температура перед зависанием.

| Раздел | Что можно сделать |
| --- | --- |
| [Запуски](docs/guide.md#сравнение-холодных-запусков) | Сравнить первые пять минут двух запусков на одном графике. |
| [Статистика игр](docs/guide.md#обложки-и-игровая-статистика) | Посмотреть время в каждой игре, число запусков, средние и пиковые температуры. |
| [Библиотека](docs/guide.md#библиотека-aurora) | Найти игру в каталоге Aurora, посмотреть обложку и историю запусков. |
| [Локальный магазин](docs/guide.md#локальный-магазин) | Проверить свои копии игр и установить их на USB с ПК или через скрипт для Aurora. |
| [Копии сохранений](docs/guide.md#резервные-копии-сохранений) | Автоматически сохранять изменения в ZIP на ПК при возврате в Aurora и проверять архивы. |

| Сравнение двух запусков | Игровая статистика |
| :---: | :---: |
| [![Прогрев процессора при двух запусках](docs/compare.png)](docs/compare.png) | [![Время в играх и температуры по каждой игре](docs/stats.png)](docs/stats.png) |

*На скриншотах показаны демонстрационные данные.*

## Установка

Для мониторинга нужна Xbox 360 с **DashLaunch** и включённой рассылкой температур. Компьютер и консоль должны быть в одной локальной сети. Для библиотеки, просмотра файлов и копирования сохранений понадобится **Aurora** с включённым FTP-сервером.

### Windows x64

1. Скачай `Xbox360Monitor-Windows-x64.zip` из [последнего релиза](https://github.com/Xcx9/Xbox360Monitor/releases/latest).
2. Распакуй архив целиком. Оставь папку `_internal` рядом с приложением.
3. Запусти **Xbox360Monitor.exe**. Устанавливать Python отдельно не нужно.

### Linux

Для запуска из исходников понадобятся Git и Python 3.12 с модулем `venv`.

```bash
git clone https://github.com/Xcx9/Xbox360Monitor.git
cd Xbox360Monitor
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./run.sh
```

[Настройка Linux Mint и зависимостей Qt](docs/guide.md#установка-в-чистом-окружении-linux) · [Сборка для Windows](docs/guide.md#windows-x64)

## Первое подключение

1. Открой Aurora на Xbox и нажми **BACK**, чтобы посмотреть IP-адрес консоли.
2. Введи этот адрес в мониторе и укажи UDP-порт рассылки DashLaunch. По умолчанию используется `7030`.
3. Дождись первого пакета. Для графиков достаточно UDP. История измерений хранится на этом компьютере в SQLite.
4. Для доступа к файлам открой **Файлы Aurora**, введи порт, логин и пароль FTP и нажми **Подключиться**.

> [!TIP]
> Если нужны только температуры и история, запусти приложение с параметром `--udp-only`. Для FTP используй доверенную локальную сеть, поскольку пароль передаётся без шифрования.

## Помощь

- [Настройка FTP и параметры запуска](docs/guide.md#подключение-по-ftp)
- [Диагностика и отметки сбоев](docs/guide.md#диагностика)
- [Установка игр на USB](docs/guide.md#установка-напрямую-на-usb)
- [Запуск тестов](docs/guide.md#тесты)

Если столкнулся с ошибкой, [создай issue](https://github.com/Xcx9/Xbox360Monitor/issues) и укажи версию программы, ОС и шаги для воспроизведения. Перед отправкой убери со скриншотов и из журналов адреса, данные профиля и пароли.
