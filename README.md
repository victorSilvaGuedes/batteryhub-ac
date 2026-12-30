# AC Control — Universal BatteryHub Add-on

An unofficial `draw` add-on for [BatteryHub (Wireless Device Battery Monitor)](https://github.com/ferloom/Wireless-Device-Battery-Monitor) that shows your air conditioner icon + live temperature on the Windows taskbar, with a clean hover card and quick controls.

Works out of the box with local Midea control ([`midea-ac-pwa`](https://github.com/victorSilvaGuedes/midea-ac-pwa)) and uses a minimal, brand-agnostic HTTP contract so you can plug in **any** AC backend (Home Assistant, Tuya, Broadlink, Daikin, LG ThinQ, etc.).

---

## Features

- Monochrome `4×4` subpixel-aligned AC icon + live temperature on the Windows taskbar
- Clean hover card with:
  - Target, indoor, and optional outdoor temperature
  - Status pill (`On`, `Off`, `Self-clean`, `Offline`)
  - Mode, fan speed, swing, power level, and live watts
  - Active feature pills (`Eco`, `Turbo`, `Sleep`, `Breeze Away`, `Purifier`, `Self-clean`, `LED off`, `Muted`)
  - Optional 24h energy usage & cost footer
- Quick right-click context menu:
  - Power toggle (`Turn on` / `Turn off`)
  - Temperature `-1°C` / `+1°C`
  - Open web dashboard
- Two native toggles inside BatteryHub's add-on settings:
  - **Show 24h energy** (`ShowEnergy`)
  - **Show outdoor temperature** (`ShowOutdoor`)
- **English by default** + **Portuguese (Brazil)** via `lang/pt-BR.txt` and runtime `lang` command support

---

## Requirements

- **Windows** with [BatteryHub](https://github.com/ferloom/Wireless-Device-Battery-Monitor)
- **Python 3** with **Pillow**:
  ```powershell
  python -m pip install pillow
  ```
- A local HTTP backend implementing the contract below (e.g. [`midea-ac-pwa`](https://github.com/victorSilvaGuedes/midea-ac-pwa))

---

## Installation

1. Open **BatteryHub** → **Add-ons** → **Unofficial**.
2. Paste this repository URL:
   ```text
   https://github.com/victorSilvaGuedes/batteryhub-ac
   ```
3. Confirm the prompt (**Yes**). BatteryHub will automatically notify you when new versions are pushed.

---

## Optional Configuration

Persistent configuration is stored at `%LOCALAPPDATA%\BatteryHub-AC\config.local.json` (kept outside the add-on folder so updates never wipe it):

```json
{
  "backend_url": "http://127.0.0.1:8000",
  "open_url": "http://127.0.0.1:8000",
  "title": "Air Conditioner",
  "api_token": "",
  "currency": "USD"
}
```

| Field | Required | Default | Description |
| --- | --- | --- | --- |
| `backend_url` | No | `http://127.0.0.1:8000` | Base URL of your local AC backend |
| `open_url` | No | Same as `backend_url` | URL opened when clicking the icon or "Open dashboard..." |
| `title` | No | Localized `"Air Conditioner"` | Custom card header title (e.g., `"Bedroom AC"`, `"Midea AC"`) |
| `api_token` | No | `""` | Optional secret sent only in the `X-API-Token` HTTP header (never in URLs) |
| `currency` | No | Auto (`BRL` if `cost_brl` is returned) | Optional currency label (`BRL`, `USD`, `EUR`, etc.) |

`settings.ini` is stored in `%LOCALAPPDATA%\BatteryHub-AC\settings.ini` **and** mirrored to the add-on's own folder so BatteryHub always displays the current toggle states.

---

## Universal HTTP Contract

To connect any AC brand or home automation server, expose these endpoints on your local network:

### 1. `GET /api/ac/state`
```json
{
  "power_on": true,
  "target_temp": 23.0,
  "indoor_temp": 24.8,
  "outdoor_temp": 30.2,
  "mode": "cool",
  "fan_speed": "auto",
  "swing": "vertical",
  "rate_select": 100,
  "watts": 640.0,
  "eco": true,
  "turbo": false,
  "sleep": false,
  "breeze_away": false,
  "purifier": false,
  "self_clean_active": false,
  "display_on": true,
  "beep": true
}
```
Only `power_on` and `target_temp` (or `indoor_temp`) are strictly needed; all other fields are optional.

### 2. `POST /api/ac/control`
Accepts partial JSON updates and returns the updated state object (same shape as `GET /api/ac/state`):
- `{"power_on": true}` / `{"power_on": false}`
- `{"target_temp": 22.0}`

### 3. `GET /api/energy/summary?range=24h` *(optional)*
```json
{
  "kwh": 4.82,
  "cost": 1.25
}
```
*(Also accepts `"cost_brl"` for backwards compatibility with `midea-ac-pwa`, formatted automatically as `R$`.)*

---

## Adapters

- **Midea AC (out of the box):** run [`midea-ac-pwa`](https://github.com/victorSilvaGuedes/midea-ac-pwa) locally on port `8000` — no extra configuration needed.
- **Home Assistant / Tuya / Broadlink / Daikin / LG ThinQ:** wrap your device API in a tiny FastAPI, Flask, or Node.js script implementing `GET /api/ac/state` and `POST /api/ac/control`, then point `backend_url` to it in `config.local.json`.

---

## Security & License

- Connects **only** to the `backend_url` you configure locally — no cloud telemetry, analytics, or third-party servers.
- Optional `api_token` is sent exclusively in the `X-API-Token` request header (never in query strings).
- Licensed under the [MIT License](LICENSE).
