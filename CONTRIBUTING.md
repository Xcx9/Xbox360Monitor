# Contributing to Xbox 360 Monitor

Reports and pull requests in English or Russian are welcome.

Start with a reproducible example. Include the app version, platform, steps, expected result and observed result. Use synthetic data. Remove IPs, credentials, profile IDs and local paths. Never attach console configuration files, save archives, games, console dumps or private logs.

## Local checks

Use a virtual environment with Python 3.12 on Linux or 3.13 on Windows. From the repository root, run

```sh
python -m pip install -r requirements-dev.txt
ruff check .
python -m unittest -v
python Xbox360.py --smoke-test
```

The tests use loopback sockets. On headless Linux set `QT_QPA_PLATFORM=offscreen`. For Aurora script changes, run `lua5.4 -e 'dofile("aurora/XMStore/Main.lua")' test_store_lua.lua`.

For UI changes, add labels through `i18n.tr` and update `ui/en.catalog`. Check both `XM_LANGUAGE=en` and `XM_LANGUAGE=ru`. Keep translated text out of file formats and protocol fields.

For changes to console writes, document the destination, failure behavior and recovery steps. Cover interrupted transfers with tests. State explicitly which checks ran on real hardware.
