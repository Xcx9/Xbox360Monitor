![Xbox 360 Monitor](docs/banner.svg)

<p align="center"><a href="README.md">English</a> · <a href="README.ru.md">Русский</a></p>

<p align="center">
  <a href="https://github.com/Xcx9/Xbox360Monitor/releases/latest"><img alt="Release" src="https://img.shields.io/github/v/release/Xcx9/Xbox360Monitor?style=flat-square&amp;color=22865a&amp;label=release"></a>
  <a href="https://github.com/Xcx9/Xbox360Monitor/actions/workflows/build.yml"><img alt="Build and tests" src="https://github.com/Xcx9/Xbox360Monitor/actions/workflows/build.yml/badge.svg?branch=main"></a>
  <img alt="Windows x64 and Linux" src="https://img.shields.io/badge/Windows_x64_%C2%B7_Linux-263442?style=flat-square">
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-22865a?style=flat-square"></a>
</p>

**See what your Xbox 360 was doing just before a freeze.** Watch four temperature sensors on your PC, mark the moment with **Ctrl+M** and open it again from history. With Aurora you can also check incomplete installs, manage storage and back up your saves.

[**Download for Windows**](https://github.com/Xcx9/Xbox360Monitor/releases/latest) · [Install on Linux](#linux) · [First connection](#first-connection) · [Report a bug](https://github.com/Xcx9/Xbox360Monitor/issues/new/choose)

[![Live temperature charts, game checks and a drive map with simulated readings](docs/tour.gif)](docs/demo/monitor.png)

*Simulated data in the desktop app. [Full-size dashboard](docs/demo/monitor.png) · [Download the 22-second demo](https://github.com/Xcx9/Xbox360Monitor/releases/download/v0.2.0/Xbox360Monitor-demo.mp4)*

## What you can do

| Start here | Try this |
| --- | --- |
| Monitoring | Track CPU, GPU, EDRAM, motherboard and fan target. Review sessions and compare the first five minutes of two starts. |
| Manage games | Find missing GOD parts, inspect XEX headers and review possible duplicates. Check files over FTP and restore selected packages from Trash. |
| Storage | See which games take up space. Copy between HDD and USB with SHA-256 verification. A move sends the original to Trash after verification. |
| Save backups | Save changes to ZIP on the PC when you return to Aurora. Verify the archive before changing anything on the console. |
| Library and Store | Browse the Aurora library. Check your own local GOD and XEX files and prepare a USB install. Games are not included. |
| Aurora themes | Browse skins and backgrounds, or make a background from your own image or short MP4 clip. |

| [Inspect game files](docs/demo/management.png) | [Explore storage](docs/demo/storage.png) |
| --- | --- |
| [![An install missing a Data file](docs/demo/management.png)](docs/demo/management.png) | [![Game sizes on a drive map](docs/demo/storage.png)](docs/demo/storage.png) |
| [Compare starts](docs/compare.png) | [See game statistics](docs/stats.png) |
| [![Two CPU temperature curves](docs/compare.png)](docs/compare.png) | [![Playtime and temperatures per title](docs/stats.png)](docs/stats.png) |

## Installation

You need a modified Xbox 360 with **DashLaunch temperature broadcasts** enabled and a PC on the same local network. File operations also need the **Aurora FTP Server** module.

### Windows x64

1. Download `Xbox360Monitor-Windows-x64.zip` from [Releases](https://github.com/Xcx9/Xbox360Monitor/releases/latest).
2. Extract the entire archive. Keep `_internal` beside `Xbox360Monitor.exe`.
3. Run **Xbox360Monitor.exe**. Python is bundled.

### Linux

With Git, Python 3.12 and the venv module installed, run

```bash
git clone https://github.com/Xcx9/Xbox360Monitor.git
cd Xbox360Monitor
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./run.sh
```

## First connection

1. Press **BACK** in Aurora to see your console's IP. Enter it in Monitor and match the DashLaunch UDP port (default `7030`). Both settings are saved on this PC.
2. Wait for the first packet. The graph updates as readings arrive. History stays in a local SQLite database. Use `--udp-only` for monitoring without FTP and cover downloads.
3. For file access, open **Aurora files** and connect with your FTP credentials. Leave **Remember FTP and connect on startup** enabled to save the profile in Windows Credential Manager or Linux Secret Service. **Forget FTP** removes the credentials.
4. Use **Ctrl+K** to find a page or action. Select **RU** or **EN** in the sidebar to change language after restart.

> [!IMPORTANT]
> Use FTP only on a trusted LAN. Credentials travel in clear text. Back up your saves before managing files. Review each scan result. Missing drives or different directory layouts can make installed games look missing. Permanent deletion from Trash cannot be undone.

## FAQ

**Do I need a new console plugin?** No. DashLaunch handles telemetry. FTP alone can list packages and their sizes. Total and free capacity need a supported XBDM connection or [experimental XMBridge](xmbridge/README.md).

**Why is the graph empty?** Check the sender IP and UDP port under **Console info**, enable broadcasts in DashLaunch, close other receivers and check local firewall rules.

**Does a clean scan guarantee a game will boot?** No. Structural checks catch common problems. Use **Verify files** to read files and compare with a matching local copy where available.

**Can I switch languages before setup?** The desktop app uses your system locale on first launch. Set `XM_LANGUAGE=en` or `XM_LANGUAGE=ru` to override it.

## Roadmap and feedback

The first priority is testing XMBridge drive reporting on hardware. Later experiments may include free RAM, on-screen notifications and drive-to-drive copies on the console. The current prototype ships as source only and has **not been verified on hardware**.

[Open an issue](https://github.com/Xcx9/Xbox360Monitor/issues/new/choose) with your OS, version and steps to reproduce. Remove console addresses, profile details and passwords first. If the app helped you track down a problem, a GitHub star helps others find it.

[Detailed guide in Russian](docs/guide.md) · [Contributing](CONTRIBUTING.md) · [MIT license for Xcx9's code](LICENSE) · [xsdk notice](xmbridge/LICENSE.xsdk)

Independent homebrew project. Third-party software, themes and artwork retain their own licenses.
