"""Приёмник температур DashLaunch. Запуск python3 XboxTemp.py [IP Xbox]."""

import csv
import socket
import struct
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

PORT = 7030
SENSORS = ("CPU", "GPU", "EDRAM", "MOBO")


def decode(data):
    # SMC command 07, four little-endian 8.8 readings starting at byte 1.
    if len(data) in (9, 10, 16, 512) and data[0] == 7:
        return [v / 256 for v in struct.unpack_from("<4H", data, 1)]
    if len(data) == 8:
        return [v / 256 for v in struct.unpack("<4H", data)]
    return []


def listen(ip):
    log = Path.home() / datetime.now().strftime("XboxTemp_%Y%m%d_%H%M%S_%f.csv")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("", PORT))
        sock.settimeout(1)
        print(f"Жду Xbox {ip} на UDP 7030. Остановка Ctrl+C. Журнал {log}", flush=True)
        with log.open("x", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "time",
                    "CPU_C",
                    "GPU_C",
                    "EDRAM_C",
                    "MOBO_C",
                    "bytes",
                    "hex_first_16",
                    "fan_target_pct",
                    "title_id",
                    "media_id",
                    "power_code",
                    "module",
                    "source_ip",
                    "source_port",
                ]
            )
            last = time.monotonic()
            while True:
                if time.monotonic() - last > 15:
                    print(
                        "15 с без данных. Проверь IP в BACK, tempbcast и порт 7030. Ожидание продолжается.",
                        flush=True,
                    )
                    last = time.monotonic()
                try:
                    data, addr = sock.recvfrom(4096)
                except TimeoutError:
                    continue
                if addr[0] != ip:
                    continue
                last = time.monotonic()
                now = datetime.now().astimezone().isoformat(timespec="milliseconds")
                values = decode(data)
                raw = data[:16].hex(" ")
                info = metadata(data)
                if values:
                    msg = "  ".join(
                        f"{name} {v:.1f} °C" for name, v in zip(SENSORS, values)
                    )
                    if info.fan_target is not None:
                        msg += f"  Цель SMC {info.fan_target}%"
                    if info.title_id or info.module:
                        msg += f"  {info.title}  Title ID {info.title_id or '—'}"
                    if info.media_id:
                        msg += f"  Media ID {info.media_id}"
                    if info.power_code is not None:
                        msg += f"  Включение {info.power_label}"
                    if len(data) == 8:
                        msg += "  [формат 8 байт, сверь с DashLaunch]"
                    if any(v < 5 or v > 110 for v in values):
                        msg += "  [проверь формат и показания]"
                else:
                    msg = f"Неизвестный формат, {len(data)} байт. Начало пакета {raw}"
                print(now[11:23], f"{addr[0]}:{addr[1]}", msg, flush=True)
                writer.writerow(
                    [
                        now,
                        *(values or [""] * 4),
                        len(data),
                        raw,
                        info.fan_target,
                        info.title_id,
                        info.media_id,
                        f"0x{info.power_code:02X}"
                        if info.power_code is not None
                        else "",
                        info.module,
                        *addr,
                    ]
                )
                f.flush()


def load_titles():
    try:
        lines = (
            Path(__file__)
            .with_name("titles.tsv")
            .read_text(encoding="utf-8")
            .splitlines()
        )
    except OSError:
        return {}
    return dict(line.split("\t", 1) for line in lines if "\t" in line)


TITLES = load_titles()


POWER_REASONS = {
    0x11: "Кнопка питания",
    0x12: "Кнопка лотка DVD",
    0x15: "Таймер RTC",
    0x20: "Питание с ИК-пульта",
    0x21: "Лоток DVD с ИК-пульта",
    0x22: "Guide с ИК-пульта",
    0x24: "Windows с ИК-пульта",
    0x30: "Аппаратный сброс",
    0x31: "Программный сброс",
    0x41: "Внешний сигнал питания",
    0x55: "Беспроводной геймпад",
    **{0x55 + i: f"Проводной геймпад {i}" for i in range(1, 6)},
}
FAN_HINT = "Целевая скорость вентилятора по расчёту SMC. Фактические обороты и ручные настройки в пакете отсутствуют."


@dataclass(frozen=True)
class Telemetry:
    fan_target: int | None = None
    module: str = ""
    path: str = ""
    title_id: str = ""
    media_id: str = ""
    power_code: int | None = None

    @property
    def fan_label(self):
        return "—" if self.fan_target is None else f"{self.fan_target} %"

    @property
    def power_label(self):
        if self.power_code is None:
            return "—"
        return f"0x{self.power_code:02X} · {POWER_REASONS.get(self.power_code, 'Неизвестный код')}"

    @property
    def title(self):
        parts = self.path.replace("\\", "/").split("/")
        if (
            self.module.lower() in ("aurora.exe", "aurora.xex")
            or parts[-1].lower() == "aurora.xex"
        ):
            return "Aurora"
        if self.title_id in TITLES:
            return TITLES[self.title_id]
        if (
            len(parts) > 1
            and parts[-1].lower() == "default.xex"
            and not parts[-2].lower().startswith(("package_", "partition"))
        ):
            return parts[-2]
        return self.module or parts[-1]


def fan_target(smc):
    """SMC 0x07 reports the controller's target, independent of overrides."""
    if smc and len(smc) in (10, 16, 512) and smc[0] == 7 and smc[9] <= 100:
        return smc[9]
    return None


def metadata(data):
    """DashLaunch TEMP_MESSAGE, offsets in bytes, IDs in console byte order."""
    fan = fan_target(data)
    if len(data) != 512 or data[0] != 7:
        return Telemetry(fan)

    def field(start, end):
        text = data[start:end].partition(b"\0")[0].decode("utf-8", "replace").strip()
        return text if text.isprintable() else ""

    def identifier(start):
        value = data[start : start + 4].hex().upper()
        return "" if value in ("00000000", "FFFFFFFF") else value

    module, path = field(16, 96), field(96, 352)
    return Telemetry(
        fan,
        "" if module.lower() == "noxex" else module,
        "" if path.lower() == r"\no\title" else path,
        identifier(352),
        identifier(356),
        data[360],
    )


def identify(data):
    info = metadata(data)
    return info.title, info.title_id


if __name__ == "__main__":
    try:
        from console_config import address, saved_ip

        ip = address(sys.argv[1]) if len(sys.argv) > 1 else saved_ip()
        if not ip:
            sys.exit("Укажи IP Xbox первым аргументом.")
        listen(ip)
    except KeyboardInterrupt:
        print("Приём остановлен.")
    except (OSError, ValueError) as err:
        sys.exit(f"Ошибка приёма или записи журнала: {err}")
