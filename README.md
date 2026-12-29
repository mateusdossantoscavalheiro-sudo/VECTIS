# VECTIS — Industrial Energy Management System (EMS / ISO 50001) & ANEEL Demand Control

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-2.0-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![Tests](https://img.shields.io/badge/pytest-20%2F20%20passing-22C55E?style=for-the-badge&logo=pytest&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL%20Mode-003B57?style=for-the-badge&logo=sqlite&logoColor=white)
![MQTT](https://img.shields.io/badge/MQTT-Eclipse%20Mosquitto-3C5280?style=for-the-badge&logo=eclipsemosquitto&logoColor=white)
![ISO 50001](https://img.shields.io/badge/ISO-50001%20EMS-2EA44F?style=for-the-badge)
![ANEEL](https://img.shields.io/badge/ANEEL-REN%201000%2F2021-0EA5E9?style=for-the-badge)
![Security](https://img.shields.io/badge/Auth-Argon2id%20%2B%20RBAC-B91C1C?style=for-the-badge)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white)
![i18n](https://img.shields.io/badge/i18n-EN%20%7C%20PT--BR%20%7C%20DE%20%7C%20ES-6366F1?style=for-the-badge)
![License](https://img.shields.io/badge/License-MIT-F59E0B?style=for-the-badge)

> **Origin:** Latin *vectis* ("lever", "crowbar", "force multiplier").  
> **Company / Plant:** **Viraldi Industrial Stamping** (`viraldi_stamping`) — the same industrial plant powering **AETHER**, **VIGILIA**, **PRAXIS**, **VECTIS**, and future **NEXUS**.  
> **Role in Ecosystem:** Cross-cutting **Electrical & Energy Efficiency Layer (ISO 50001)** reading live machine states from **VIGILIA** (`vigilia_historian.db` read-only sync or MQTT) and publishing load-shed commands for future **NEXUS** orchestration.

---

## What Makes VECTIS Real & Interactive (v2.0)

1. **Interactive Control Room HUD:** Sidebar-navigated Dark Mode SCADA workspace with **Overview**, **Assets & CRUD**, **Tariffs & Contract**, **Efficiency ROI**, and **Events & Audit**.
2. **Full Substation Assets CRUD:** Create, edit, and delete industrial loads (`rated_power_kw`, `voltage`, `IE1`–`IE5` motor class, `CRITICAL`/`HIGH`/`SHEDDABLE` tier, `RUN`/`IDLE`/`FAULT` duty state simulating `VIGILIA`, and live `load_factor_pct`).
3. **Real ANEEL REN 1000/2021 Regulatory Engine:** Editable Group A contracted demand (`75–500 kW` presets or custom), horo-seasonal tariffs (`GREEN` / `BLUE`, `OFF-PEAK` / `PEAK`), **5% tolerance band**, **2× demand overrun penalty**, and estimated monthly reactive excess risk (**UFER** when $\cos\varphi < 0.92$).
4. **Live 15-Minute Demand Forecaster + Auto-SHED / Auto-RESTORE (`1x`–`30x`):** Watch real billing windows fill, project end-of-window demand, trigger **AUTO** cascade load shedding at the threshold (default `92%`), and **automatically restore** shed assets once demand stabilizes safely below the **10% hysteresis band** (`82%`) with no active peak spike.
5. **Strict `VIGILIA` Live Gate & Explicit Simulation Mode:** `VECTIS` operates exclusively with **deterministic, live data from `VIGILIA`** by default (`vigilia_sync_enabled=1`, `simulation_mode=0`). When `VIGILIA` is missing, `OFFLINE` (`DDEATH`), or stale (>30s without telemetry), power freezes at `0.00 kW`, the billing clock pauses, capacitor controls lock, and the **"Waiting for VIGILIA"** gate appears. **Simulation controls** (`Peak Spike`, scenarios, and `1x–30x` speed) stay hidden in the UI and return **`403 Forbidden`** unless `VIGILIA Auto-Sync` is explicitly turned OFF and **`Simulation Mode`** is turned ON (mutually exclusive). Returning to live sync automatically clears leftover `>100%` load factors and `SHED` flags.
6. **Interactive Power Triangle & Capacitor Bank Simulator:** Dual-layer SVG showing **uncorrected** vs. **corrected** power triangles with a live **`0–120 kVAR` slider**, **Auto-Size**, and real-time current ($\Delta I$) / apparent power ($\Delta S$) savings.
7. **One-Click Industrial Scenarios:** Instantly test **Normal Shift**, **Overload (>100%)**, **Low PF Crisis**, **Night Idle**, and **Reset Window**.
8. **Complete Dynamic `i18n` (`EN | PT-BR | DE | ES`):** Zero mixed strings — including advisor recommendations, statuses, actions, gate overlay, and mode badges (`AUTO` / `ADVISORY` ↔ `CONSULTIVO`).

---

## Ecosystem Architecture

```mermaid
flowchart LR
    subgraph OT["Plant Assets (CRUD in VECTIS)"]
        M1["press_01\n(IE2 · 75 kW)"]
        M2["cnc_01\n(IE4 · 37 kW)"]
        M3["conveyor_01\n(IE3 · 11 kW)"]
        M4["robot_01\n(IE4 · 18 kW)"]
    end

    subgraph VECTIS["VECTIS v2.0 — Energy & Efficiency Engine"]
        SIM["Three-Phase Physics\n+ Capacitor Simulator"]
        DEM["15-min Demand Forecaster\n(1x–30x Clock) + ANEEL REN 1000"]
        ROI["IE1→IE5 ROI & UFER\nFinancial Engine"]
        EDB[("vectis_energy.db\nSQLite WAL")]
        ADB[("vectis_auth.db\nArgon2id · RBAC · Audit")]
        UI["Control Room HUD\n5 Tabs · SVG · i18n"]
    end

    subgraph ECO["Ecosystem Integrations"]
        VIG["VIGILIA (UNS · RUN/IDLE/FAULT/OFFLINE)"]
        AET["AETHER (CMMS · Work Orders / RPN)"]
        NEX["NEXUS (Future · APS Contract)"]
    end

    VIG -.->|"Read-only SQLite / MQTT"| SIM
    VIG -.->|"Fault / Anomaly Events"| AET
    M1 & M2 & M3 & M4 --> SIM --> EDB
    EDB --> DEM & ROI --> UI
    DEM -.->|"SHED / RESTORE (MQTT)\nuns/.../vectis/loadshed/{asset_id}"| VIG
    DEM -.->|"Future APS contract"| NEX
    ADB <-->|"Auth · RBAC · Audit"| UI
```

---

## Core Electrical & Regulatory Models

### 1. Three-Phase Power Triangle & Capacitor Compensation

$$
S = \frac{\sqrt{3} \cdot V_L \cdot I_L}{1000} \quad [\text{kVA}], \qquad P = S \cdot \cos\varphi \quad [\text{kW}], \qquad Q = \sqrt{S^2 - P^2} \quad [\text{kVAR}]
$$

$$
Q_c = P \cdot \left(\tan(\arccos(\cos\varphi_1)) - \tan(\arccos(\cos\varphi_2))\right) \quad [\text{kVAR}]
$$

### 2. 15-Minute Demand Window Projection

$$
D_{\text{proj}} = 4 \cdot \left(E(t) + P_{\text{inst}} \cdot \frac{15 - t}{60}\right) \quad [\text{kW}]
$$

### 3. ANEEL REN 1000/2021 Demand Overrun Penalty

With contracted demand $D_c$, tolerance $tol = 5\%$, demand tariff $T_d$, and multiplier $m = 2$:

- If $D \le D_c \cdot (1 + tol/100)$: **penalty = R\$ 0.00**
- Otherwise: **penalty** $= (D - D_c) \cdot T_d \cdot m$

### 4. Motor Efficiency Upgrade ROI (`IE1 → IE5`)

$$
P_{\text{saved}} = P_{\text{mech}} \cdot \left(\frac{1}{\eta_{\text{old}}} - \frac{1}{\eta_{\text{new}}}\right), \qquad E_{\text{saved/year}} = P_{\text{saved}} \cdot H_{\text{op}}
$$

---

## VIGILIA Integration (Bidirectional & Non-Intrusive)

To guarantee **zero impact on `AETHER ↔ VIGILIA`** while supporting real demand-response actuation, the integration combines two clean channels:

1. **Inbound (`VIGILIA → VECTIS` — Read-Only State Sync):** `VECTIS` opens `../VIGILIA/vigilia_historian.db` in **strict read-only SQLite URI mode** (`?mode=ro`, override via `VECTIS_VIGILIA_DB`). It **never** writes to or alters `VIGILIA`'s database.
   - Reads latest `telemetry` (`status`, `temperature_c`, `vibration_mm_s`, `cycle_time_ms`) and `asset_events` (`online_state`: `ONLINE` / `OFFLINE`).
   - **Heartbeat timeout:** if a device stops reporting for longer than `VECTIS_VIGILIA_STALE_SEC` (default `30s`), it is forced **`OFFLINE` (`0.00 kW`)** even without a `DDEATH` packet.
   - **Deterministic live mode & single-request polling:** zero random jitter in live `VIGILIA` mode; `/api/v1/energy/overview` embeds `demand_history` to prevent polling races and duplicate `SHED` events.
   - **Independent `Peak Spike`:** the **Peak Spike** button works both in live `VIGILIA` sync mode and in explicit `Simulation Mode`, allowing instant demand-response tests on top of real telemetry (while Scenarios & Sim Speed remain locked to `Simulation Mode`).
   - **Port isolation:** `VECTIS` runs on **`8001`**, `VIGILIA` on **`8000`**.

2. **Outbound (`VECTIS → VIGILIA` — MQTT Load Shedding Commands):** When `VECTIS_MQTT_ENABLED=true`, every **AUTO** or **MANUAL** `SHED` / `RESTORE` action (including **10% hysteresis auto-restore**) publishes a QoS 1 JSON command to:

```text
uns/viraldi_stamping/vectis/loadshed/{asset_id}
```

```json
{
  "timestamp": "2026-12-29T02:44:00Z",
  "source": "VECTIS_EMS_v1",
  "window_id": "2026-12-29T02:40Z#02",
  "asset_id": "conveyor_01",
  "action": "SHED",
  "reason": "PROJECTED_DEMAND_EXCEEDS_THRESHOLD",
  "projected_kw": 146.2,
  "contract_limit_kw": 130.0,
  "kw_relieved": 11.2
}
```

`VIGILIA`'s `simulator/machine_sim.py` subscribes to `uns/viraldi_stamping/vectis/loadshed/{machine_id}`: on **`SHED`**, it holds the machine in `IDLE` (`cycle_time_ms=0`, no part production); on **`RESTORE`**, it immediately resumes `RUN`.

| VIGILIA State (`telemetry` / `asset_events`) | VECTIS Electrical Behavior |
| :--- | :--- |
| `ONLINE` + `RUN` | **100%** of configured load factor (`kW`, `kVAR`, `THD_i`) |
| `ONLINE` + `IDLE` | **25%** standby draw |
| `ONLINE` + `FAULT` | **3%** residual control/panel draw |
| `OFFLINE` (`DDEATH` or stale >30s) | **0.00 kW / 0.00 A / 0.00 kVAR** |
| `SHED` (by VECTIS) | **0.00 kW** (auto-restores below `threshold - 10%` with no active spike) |

### Environment Setup (`.env`) & MQTT Credentials

`dashboard/app.py` automatically loads `.env` via `python-dotenv`. First copy `.env.example` to `.env` in the `VECTIS/` root:

```powershell
# Windows (PowerShell)
Copy-Item .env.example .env
```

```bash
# Linux / macOS
cp .env.example .env
```

Then edit `.env` using one of the options below:

#### Option A — Matching `VIGILIA`'s Dev Public Broker (`broker.hivemq.com`)

```env
VECTIS_PORT=8001
VECTIS_MQTT_ENABLED=true
VECTIS_MQTT_HOST=broker.hivemq.com
VECTIS_MQTT_PORT=1883
VECTIS_MQTT_USER=
VECTIS_MQTT_PASSWORD=
VECTIS_VIGILIA_STALE_SEC=30
```

> Leave `VECTIS_MQTT_USER` and `VECTIS_MQTT_PASSWORD` **empty** for anonymous brokers (`broker.hivemq.com`). `MqttBridge` assigns a unique `client_id` automatically and supports `paho-mqtt` 1.x and 2.x.

#### Option B — Local / Production Eclipse Mosquitto (Authenticated + ACL)

```env
VECTIS_PORT=8001
VECTIS_MQTT_ENABLED=true
VECTIS_MQTT_HOST=localhost
VECTIS_MQTT_PORT=1883
VECTIS_MQTT_USER=vectis_ems
VECTIS_MQTT_PASSWORD=your_strong_password
VECTIS_COOKIE_SECURE=true
```

Add the least-privilege ACL entry to `VIGILIA`'s `mosquitto/config/acl.conf`:

```text
user vectis_ems
topic read spBv1.0/viraldi_stamping/#
topic write uns/viraldi_stamping/vectis/#
```

> **Tip (CPU / Lag):** When running all 4 `VIGILIA` simulators locally alongside `VECTIS`, start them with `--interval 5.0` to cut CPU and MQTT overhead while staying comfortably inside the `30s` heartbeat timeout.

---

## Integration Validation (`VIGILIA` ↔ `VECTIS` Live Evidence)

Both systems were validated running simultaneously on the `viraldi_stamping` plant (`VIGILIA` on `:8000`, `VECTIS` on `:8001`, `VIGILIA: SYNC ON`):

### 1. Live Power Triangle, Capacitor Bank & Proportional Load (`2047` Historian Rows)

`press_01` (`RUN` → `63.2 kW`), `cnc_01` (`RUN` → `29.5 kW`), `conveyor_01` (`IDLE` → `2.3 kW`), and `robot_01` (`FAULT` → `0.4 kW`) reflected in real time, with `12.0 kVAR` capacitor compensation raising PF from **`0.88 → 0.92`** (`8.0 A` and `5.2 kVA` saved).

![VIGILIA and VECTIS live Power Triangle and load distribution](docs/evidence/01_vigilia_vectis_power_triangle.jpg)

### 2. Per-Asset State & Sensor Sync (`2343` Historian Rows)

After `conveyor_01` transitioned from `IDLE` to `RUN` in `VIGILIA`, `VECTIS` automatically ramped it from `2.3 kW` to **`9.02 kW`**, while keeping `robot_01` (`FAULT`, `65.51°C`, `6.69 mm/s`) at residual panel draw (**`0.45 kW`**).

![VIGILIA and VECTIS live per-asset state sync](docs/evidence/02_vigilia_vectis_assets_sync.jpg)

### 3. Bidirectional Load Shedding (`VECTIS → VIGILIA` over MQTT)

With **`Simulation: OFF`** and **`AUTO`** mode enabled, `VECTIS` triggered a **`SHED`** on `conveyor_01` over MQTT (`uns/viraldi_stamping/vectis/loadshed/conveyor_01`), and **`VIGILIA` immediately held `conveyor_01` in `IDLE` (`29.1°C`, `0.19 mm/s`)** while mirroring `press_01` (`FAULT` → `2.0 kW`), `cnc_01` (`RUN` → `30.3 kW`), and `robot_01` (`RUN` → `14.4 kW`) 1:1 in real time.

![Bidirectional SHED command stopping conveyor_01 in VIGILIA](docs/evidence/03_bidirectional_shed_live.jpg)

### 4. Automatic `SHED` → Stabilize → `RESTORE` Audit Trail

27 seconds later, after demand dropped safely below the 10% hysteresis band (`54.4 kW <= 106.6 kW`), `VECTIS` automatically issued **`RESTORE`** and brought `conveyor_01` back from `IDLE` to `RUN` in `VIGILIA`:

![AUTO SHED and RESTORE event log](docs/evidence/04_auto_shed_restore_log.png)

### 5. Full Triple-Ecosystem Live Validation (`VIGILIA` + `VECTIS` + `AETHER`)

All three **Viraldi Industrial Stamping** platforms running simultaneously with zero interference (`Simulation: OFF`, `VIGILIA: SYNC ON`):

- **`conveyor_01` Fault Cascade:** `VIGILIA` reported **`FAULT`** (`46.9°C`, `5.89 mm/s`) → `VECTIS` immediately dropped `conveyor_01` to **`0.3 kW` (`FAULT`)** while keeping `press_01` (`67.5 kW`), `cnc_01` (`30.3 kW`), and `robot_01` (`14.4 kW`) at full load → **`AETHER`** automatically opened **`MWO-2026-0023` (`CRITICAL`, `HIGH_VIB_NORMAL_TEMP`, `RPN 140`)**.

![Triple ecosystem live validation - conveyor_01 fault](docs/evidence/05_triple_system_conveyor_fault.jpg)

- **`cnc_01` Fault + `robot_01` Idle Cascade:** `VIGILIA` reported `cnc_01` **`FAULT`** (`68.3°C`, `6.19 mm/s`, `0 ms`) and `robot_01` **`IDLE`** (`46.7°C`, `0.22 mm/s`) → `VECTIS` mirrored `cnc_01` at **`0.9 kW` (`FAULT`)** and `robot_01` at **`3.6 kW` (`IDLE`)** → **`AETHER`** automatically opened **`MWO-2026-0022` (`CRITICAL`, `HIGH_VIB_NORMAL_TEMP`, `RPN 140`)**.

![Triple ecosystem live validation - cnc_01 fault and robot_01 idle](docs/evidence/06_triple_system_cnc_fault.jpg)

---

## API Endpoints

| Method | Endpoint | Auth / Role | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | Public | Liveness probe. |
| `GET` | `/api/v1/auth/status` | Public | Setup and session status. |
| `POST` | `/api/v1/auth/setup` | Public (once) | Atomic first-time `admin` creation (`BEGIN IMMEDIATE`). |
| `POST` | `/api/v1/auth/login` | Public (5/min) | Argon2id check + opaque `HttpOnly` cookie. |
| `POST` | `/api/v1/auth/logout` | Cookie | Revokes session hash and clears cookie. |
| `GET` | `/api/v1/energy/overview` | `require_auth` | Live KPIs, financial penalties, advice, and assets. |
| `GET` | `/api/v1/energy/demand` | `require_auth` | Current 15-min window & curve points. |
| `GET` | `/api/v1/energy/events` | `require_auth` | Recent `AUTO` / `MANUAL` load-shed events. |
| `GET` | `/api/v1/energy/windows` | `require_auth` | Closed 15-min billing windows & penalties. |
| `GET` | `/api/v1/audit` | `admin` / `engineer` | Security and CRUD audit trail. |
| `GET/POST` | `/api/v1/assets` | `auth` / `control` | List or create substation assets. |
| `PUT/DELETE` | `/api/v1/assets/{id}` | `admin` / `engineer` | Edit power/class/duty/load% or remove asset. |
| `GET/PUT` | `/api/v1/config` | `auth` / `control` | Read or update contract, tariffs, and sim speed. |
| `POST` | `/api/v1/simulation/scenario` | `admin` / `engineer` | Apply `NORMAL`, `OVERLOAD`, `LOW_PF`, `NIGHT_IDLE`, `RESET_WINDOW`. |
| `POST` | `/api/v1/simulation/capacitor` | `admin` / `engineer` | Set capacitor bank kVAR or `auto`. |
| `POST` | `/api/v1/loadshed/{id}` | `admin` / `engineer` | Manual `SHED` or `RESTORE`. |
| `POST` | `/api/v1/loadshed/mode` | `admin` / `engineer` | Toggle `AUTO` vs `ADVISORY`. |
| `POST` | `/api/v1/loadshed/spike` | `admin` / `engineer` | Inject temporary peak load surge. |
| `POST` | `/api/v1/roi/motor-upgrade` | `require_auth` | Compute `IE1 → IE5` annual ROI & loss comparison. |
| `GET` | `/api/v1/power-quality/pf-correction` | `require_auth` | Required capacitor bank sizing (kVAR). |
| `GET` | `/api/v1/integrations/vigilia` | `require_auth` | Read-only status & latest snapshot from `VIGILIA`. |
| `POST` | `/api/v1/integrations/vigilia/sync` | `admin` / `engineer` | Pull latest `RUN`/`IDLE`/`FAULT`/`OFFLINE` states from `VIGILIA`. |

---

## Quick Start

### Local (Python)

```bash
pip install -r requirements.txt
python -m dashboard.app
# or: uvicorn dashboard.app:app --port 8001 --reload
```

Open `http://127.0.0.1:8001` (port `8001` avoids colliding with **VIGILIA** on `8000`), create the initial `admin` (password min. 8 chars), and try:
1. Click **Overload (>100%)** on the Overview chart to watch **AUTO** mode shed `conveyor_01` and calculate the ANEEL penalty risk.
2. Drag the **Capacitor Bank** slider (or click **Auto-Size**) to watch the Power Triangle shrink, `PF` climb toward `0.96`, and line current drop in real time.
3. Open **Assets & CRUD** to add a heavy motor (e.g., `80 kW` compressor) and switch its `VIGILIA` duty state (`RUN` / `IDLE` / `FAULT`).

### Tests

```bash
python -m pytest -v
```

### Docker Compose

```bash
docker compose up --build
```

---

## License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.
