# Unraid × Odysseus — implementatieplan

Doel: Unraid-server (192.168.0.215) READ-ONLY uitlezen via Odysseus:
dashboard-widget (array-status, disk-temperaturen, CPU/RAM, containers/VM's)
plus een agent-tool zodat de lokale AI dezelfde data kan noemen.

Alle bestaande code-referenties hieronder zijn gelezen in deze repo.

---

## 1. Architectuuroverzicht

```
┌──────────────────────────── Unraid (192.168.0.215) ────────────────────────────┐
│  Unraid Connect API  /api/v2/...   (GET-only, API-key via ?api_key=... of header)│
└───────────────▲────────────────────────────────────────────────────────────────┘
                │ httpx.AsyncClient, timeout=5s, alleen GET op whitelist
┌───────────────┴────────────────────────────────────────────────────────────────┐
│  services/unraid_service.py  (NIEUW)                                           │
│   • UnraidService: load config (base_url + api_key uit integrations.json,     │
│     versleuteld via src/secret_storage.encrypt)                               │
│   • READ_ONLY_WHITELIST: frozenset van exacte paden                           │
│   • get_status() → één samengevoegd dict (array, disks, cpu/ram, docker, vms) │
│   • short TTL-cache (~20s) zodat widget-poll + agent-call elkaar niet dubbel   │
│     lastigvallen; bij fout: {"available": False, "offline": True}              │
└───────┬───────────────────────────────┬────────────────────────────┬───────────┘
        │ (a)                           │ (b)                        │ (c)
┌───────▼──────────────┐  ┌─────────────▼──────────────┐  ┌──────────▼──────────────────┐
│ routes/unraid_routes │  │ agent-tool "unraid_status" │  │ INTEGRATION_PRESETS["unraid"]│
│  /api/unraid/status  │  │  src/tools/unraid.py       │  │  preset in src/integrations  │
│  dependencies=[      │  │  + schema in               │  │  → bestaande api_call-tool   │
│   Depends(require_   │  │    src/tool_schemas.py     │  │    kan ook Unraid (GET-only  │
│   admin)]            │  │  + dispatch in             │  │    via eigen whitelist-check)│
│  (patroon:           │  │    src/tool_execution.py   │  │                              │
│   laptop_meter_routes)│  │  + hints in src/tool_index│  │                              │
└───────▲──────────────┘  └────────────────────────────┘  └──────────────────────────────┘
        │ poll 30s
┌───────┴──────────────────────────────────────────────────────────────────────────────┐
│  static/js/unraidMeter.js + static/css/unraid-meter.css  (patroon laptopMeter.js)    │
│  sidebar-knop vóór #sidebar-user-bar, popup-panel, "offline"-status bij fouten        │
└───────────────────────────────────────────────────────────────────────────────────────┘
```

Netwerk: `docker-compose.yml` draait de odysseus-service op het **bridge**
netwerk (alleen poort-mapping `127.0.0.1:7011:7000`, geen `network_mode: host`).
Uitgaand verkeer naar het LAN (192.168.0.215) werkt vanuit bridge-NET normaliter
zonder meer; host networking is **niet** nodig. Alleen als de laptop-firewall
docker-bridges blokkeert, `network_mode: host` overwegen (uitgesteld, niet in
dit plan). De bestaande integraties (Home Assistant, Miniflux) tonen al dat
LAN-doelen via `execute_api_call` werken.

---

## 2. Bestands-per-bestands plan

### Nieuwe bestanden

| Bestand | Inhoud |
|---|---|
| `services/unraid_service.py` | `UnraidService` + `READ_ONLY_WHITELIST` + `get_status()` + TTL-cache. Zie §3. |
| `routes/unraid_routes.py` | `setup_unraid_routes()` → `APIRouter(tags=["unraid"], dependencies=[Depends(require_admin)])` met `GET /api/unraid/status`. Exact het patroon van `routes/laptop_meter_routes.py` (`setup_laptop_meter_routes(path)` geeft een router terug met `@router.get("/api/laptop-meter")`). |
| `src/tools/unraid.py` | `async def do_unraid_status(content: str) -> Dict` — parse args met `_parse_tool_args` (uit `src/tools/_common.py`, zoals `do_api_call` in `src/tools/system.py` regel ~709), roept `UnraidService.get_status()` aan, geeft `{"output": ..., "exit_code": 0}` terug. |
| `static/js/unraidMeter.js` | Sidebar-knop + panel + polling (zie §5). |
| `static/css/unraid-meter.css` | Stijl, kopieerpatroon van `static/css/laptop-meter.css` (ids `#unraid-meter`, `#unraid-meter-rail`, `.unraid-meter-details` …). |
| `tests/test_unraid_service.py` | Whitelist + service-tests (gemockte httpx). |
| `tests/test_unraid_routes.py` | Route-tests incl. admin-only-check (patroon `test_route_is_admin_only` in `tests/test_laptop_meter.py`). |

### Bestaande bestanden — wijzigingen

| Bestand | Waar | Wat |
|---|---|---|
| `app.py` | direct na de laptop-meter-registratie (nu regel ~861-862: `from routes.laptop_meter_routes import setup_laptop_meter_routes` / `app.include_router(setup_laptop_meter_routes())`) | `from routes.unraid_routes import setup_unraid_routes` + `app.include_router(setup_unraid_routes())` |
| `src/integrations.py` | `INTEGRATION_PRESETS` dict (na `"freshrss"`) | preset `"unraid"`: `auth_type: "query"`, `auth_param: "api_key"`, description met de whitelist-endpoints (GET-only). De bestaande `execute_api_call` ondersteunt `auth_type == "query"` al (`params[param_name] = api_key`). |
| `src/integrations.py` | `execute_api_call`, het stuk `strip_suffixes`-dict | optioneel `"unraid": ["/api/v2"]` toevoegen zodat gebruikers `http://192.168.0.215/api/v2` als base URL mogen invallen. |
| `src/tools/unraid.py` → `src/tool_implementations.py` | re-export-blok (zoals `do_api_call` daaruit wordt geëxporteerd; `tests/test_tool_implementations_shim.py` assert de shim-lijst) | `do_unraid_status` re-exporteren + naam toevoegen aan de shim-lijst in de test. |
| `src/tool_schemas.py` | `FUNCTION_TOOL_SCHEMAS` (na de `api_call`-entry, regel ~1119) | nieuw schema `unraid_status` (parameters: `section` optioneel enum `array|disks|cpu|ram|docker|vms|all`). |
| `src/tool_schemas.py` | `function_call_to_tool_block`, de tuple `elif tool_type in ("manage_tasks", "manage_skills", "api_call", ...)` (regel ~2363) | `"unraid_status"` toevoegen zodat args als JSON-`content` worden doorgegeven. |
| `src/tool_execution.py` | dispatch-keten rond regel 2286 (`elif tool == "api_call": ... result = await dispatched(do_api_call(content))`) | nieuwe tak `elif tool == "unraid_status": desc = "unraid_status"; result = await dispatched(do_unraid_status(content))`; import toevoegen bij `from src.tool_implementations import (...)` regel ~1951. |
| `src/tool_index.py` | `BUILTIN_TOOL_DESCRIPTIONS` (na `"api_call"` regel ~144) | beschrijving: "Read-only status of the user's Unraid NAS server: array state, disk temperatures, CPU/RAM, docker containers, VMs." |
| `src/tool_index.py` | keyword-intent frozenset bij regel ~508-515 (`{"api_call", "api call", "integration", ...}` → `{"api_call"}`) | `"unraid"` toevoegen aan die set én `{"api_call", "unraid_status"}` als target, of eigen frozenset `{"unraid", "nas", "server status", "disk temperature"}` → `{"unraid_status"}`. |
| `src/tool_security.py` | `NON_ADMIN_BLOCKED_TOOLS` (set rond regel 44-80, bevat `"api_call"`) | `"unraid_status"` toevoegen — het is een LAN/serversurface, admin-only. |
| `src/tool_policy.py` | `_COMMON_TOOL_NAMES` (set rond regel 76+, bevat `"api_call"`) | `"unraid_status"` toevoegen zodat het overal in de policy-telling consistent is. |
| `static/index.html` | naast regel 2727 (`<script type="module" src="/static/js/laptopMeter.js"></script>`) | `<script type="module" src="/static/js/unraidMeter.js"></script>` |
| `docker-compose.override.yml` | volumes-lijst (na de laptop-meter-regels) | bind-mounts voor `routes/unraid_routes.py`, `services/unraid_service.py`, `static/js/unraidMeter.js`, `static/css/unraid-meter.css` zodat de lokale branch-hotfix-stijl werkt. |
| `tests/test_laptop_meter.py`-patroon → nieuwe `tests/test_unraid_routes.py` | — | UI-hook-test: `"/static/js/unraidMeter.js" in static/index.html` (zoals `test_ui_hooks_are_in_place`). |

**Bewust NIET gewijzigd:** `static/js/init.js`, `panels.js`, `tileManager.js`.
De laptop-meter is géén paneel/venster maar een zelfstandige ES-module die
`start()` bij import draait (`if (typeof document !== 'undefined') start();`)
en zichzelf in `#sidebar` vóór `#sidebar-user-bar` inplaceert. Unraid volgt
exact dat patroon — dus geen wijziging in die bestanden nodig.

---

## 3. Read-only whitelist + service-laag

### Whitelist (Unraid Connect API v2, alleen GET)

| Functie | Pad |
|---|---|
| Array-status | `GET /api/v2/storage/array` |
| Disk-temperaturen | `GET /api/v2/storage/disks` |
| CPU-gebruik | `GET /api/v2/system/cpu` |
| RAM-gebruik | `GET /api/v2/system/memory` |
| Docker-containers | `GET /api/v2/docker/containers` |
| VM's | `GET /api/v2/virtualization/vms` |

> Let op: de exacte paden/shape van de Unraid Connect API (v2) verifiëren we
> tegen de onafhankelijke research-thread (`docs/unraid-api-research.md` +
> `scripts/unraid_probe.py`, nog niet in deze branch). De whitelist is een
> module-constante, dus pad-correcties zijn één-regel-wijzigingen.

### Forceer in de service-laag

```python
# services/unraid_service.py
READ_ONLY_WHITELIST = frozenset({
    "/api/v2/storage/array",
    "/api/v2/storage/disks",
    "/api/v2/system/cpu",
    "/api/v2/system/memory",
    "/api/v2/docker/containers",
    "/api/v2/virtualization/vms",
})

class UnraidService:
    def __init__(self, timeout: float = 5.0, cache_seconds: float = 20.0): ...

    async def _get(self, path: str) -> dict | None:
        # Drie onafhankelijke guards vóór elke request:
        # 1. method is hardcoded "GET" — er is géén POST/PUT/DELETE-pad in deze klasse
        # 2. path must be in READ_ONLY_WHITELIST (exacte match, geen prefix/regex)
        # 3. base_url host must match de geconfigureerde Unraid-base-URL
        #    (geen path-traversal via "../" — urlparse-normalisatie)
        ...
```

- Er bestaat in `UnraidService` simpelweg geen methode die een ander HTTP-method
  kan gebruiken: alleen `client.get(...)`. Whitelist-afdwaling gooit
  `ValueError("path not whitelisted")`.
- `get_status()` roept de whitelist-endpoints parallel aan
  (`asyncio.gather(..., return_exceptions=True)`), cachet het resultaat
  `cache_seconds` (default 20s; widget pollt 30s, agent-calls binnen het TTL-venster
  zijn gratis), en geeft bij falen `{"available": False, "offline": True}` terug —
  zelfde semantiek als `LaptopMeter.read()` → `{"available": False}`.
- De bestaande generieke `api_call`-tool (`do_api_call` in `src/tools/system.py`)
  blijft willekeurige method/paden naar de Unraid-integratie kunnen sturen.
  Mitigatie: de preset-description zegt expliciet GET-only, en optioneel kan
  `execute_api_call` een per-preset method-denylist krijgen
  (`{"unraid": {"POST","PUT","PATCH","DELETE"}}`) — aanbevolen in fase 4,
  niet vereist voor fase 1-3.

---

## 4. API-key: veilige opslag

Bestaand mechanisme, volledig hergebruikt:

- De Unraid-integratie is een gewone entry in `data/integrations.json`
  (`INTEGRATIONS_FILE` in `src/constants.py` regel 72).
- `save_integrations()` in `src/integrations.py` encrypteert `api_key` at rest
  via `_encrypt_integration_secrets()` → `src/secret_storage.encrypt()`
  (Fernet, sleutel in `data/.app_key` mode 0600, `enc:`-prefix, idempotent).
  `load_integrations()` decrypteert alleen voor runtime-gebruik.
- Auth-vorm: Unraid accepteert de key als query-parameter; de preset gebruikt
  `auth_type: "query"`, `auth_param: "api_key"` — dat pad bestaat al in
  `execute_api_call` (`params[param_name] = api_key`).
- `UnraidService` leest de key via `get_integration(...)` / `load_integrations()`
  (al gedecrypteerd, alleen in het procesgeheugen).
- **NOOIT loggen:** de service logt alleen `log.info("unraid status fetched")`
  zonder URL-params; httpx-request-logging staat niet aan. De bestaande
  `mask_integration_secret()` (`api_key[:4]****`) is het enige wat de UI te
  zien krijgt — dat doet de integraties-API al.
- Instellingen-UI (fase 4): geen nieuwe opslag nodig — de gebruiker voegt de
  integratie toe via het bestaande integratie-scherm (preset "Unraid", base URL
  `http://192.168.0.215`, API-key plakken). `routes/prefs_routes.py` is een
  per-user key/value-store zonder encryptie en is daarom níét de plek voor de key.

---

## 5. Dashboard-widget (patroon laptopMeter.js)

`static/js/unraidMeter.js`, ES-module, `start()` bij import:

- **Knoppen:** `#unraid-meter` in `#sidebar` (`sidebar.insertBefore(button,
  document.getElementById('sidebar-user-bar'))`) en `#unraid-meter-rail` vóór
  `#rail-settings` — exact `build(sidebar)` uit laptopMeter.js.
- **Knop-inhoud:** array-badge (`STARTED`/`STOPPED`/`--`) + mini-samenvatting
  "3 disks > 45 °C" of "2 containers".
- **Panel** `#unraid-details` (role=region, aria-label "Unraid"), geopend via
  `openPanel()`/`closePanel()` met `registerEscapeLayer` uit
  `./escMenuStack.js` (bestaand import-pad, gebruikt door laptopMeter.js):
  - Array-status badge (`.unraid-badge.started/.stopped`)
  - Disk-temp-tabel: `<table>` met kolom disk / temp / status; rij rood bij
    drempel (default > 45 °C, const `HOT_TEMP_C`).
  - CPU/RAM-balken: `.unraid-track > div` met `style.width = percent%`,
    identiek aan `.laptop-meter-track` (warn-kleur bij ≥ 90%, bestaande
    `--color-warning` variabele).
  - Container/VM-lijst: `<ul>` met naam + state-badge (running/stopped/paused).
- **Polling:** `POLL_MS = 30_000`; `poll()` doet `fetch('/api/unraid/status')`;
  `response.ok && data.available` → `render(data)`, anders
  `setStale('Unraid offline')` met `.stale`-class (opacity 0.45, patroon
  laptop-meter.css regel 24-25). 401/403 → "sign in again", 10× vertraagd
  pollen — letterlijk het `poll()`-patroon uit laptopMeter.js.
- **`visibilitychange`**-handler: pollen pauzeren als de tab hidden is
  (bestaande `schedule()`-helper overnemen).
- **CSS** `static/css/unraid-meter.css`: kopieer de structuur van
  `laptop-meter.css` (button-rijen, details-popup positionering, track/balk,
  stale-opacity) met `unraid-`-prefix en `color-mix(in srgb, var(--fg) …)`
  voor theme-compat.

Backend-response-vorm van `GET /api/unraid/status` (de widget rendert dit 1-op-1):

```json
{
  "available": true,
  "array": {"state": "STARTED", "size": "...", "free": "..."},
  "disks": [{"name": "sdb", "temp_c": 41, "temp_max_c": 45}],
  "cpu": {"percent": 12, "cores": 8},
  "ram": {"used_mb": 6100, "total_mb": 16000, "percent": 38},
  "containers": [{"name": "odysseus", "state": "running"}],
  "vms": [{"name": "win11", "state": "running"}],
  "fetched_at": 1730000000
}
```

---

## 6. Beveiliging

- **`require_admin`** op de router: `APIRouter(tags=["unraid"],
  dependencies=[Depends(require_admin)])` — exact `routes/laptop_meter_routes.py`
  regel ~42; `require_admin` uit `core/middleware.py` regel 57.
- **Geen schrijfacties:** whitelist bevat alleen paden die de service uitsluitend
  met GET benadert (§3); er is geen POST/PUT/DELETE-codepad in `UnraidService`.
- **Timeouts:** `httpx.AsyncClient(timeout=5.0)` (korter dan de 30s van
  `execute_api_call`, want de widget pollt); per-endpoint-fouten degraden tot
  `null`-velden in plaats van een faal-endpoint.
- **Unraid offline:** service geeft `{"available": False, "offline": True}`;
  widget toont stale-staat "Unraid offline"; agent-tool geeft
  `{"error": "Unraid unreachable", "exit_code": 1}`.
- **SSRF:** de base URL is een expliciet geconfigureerd LAN-adres; de bestaande
  `check_outbound_url`-guard van `execute_api_call` laat private IP's toe
  (standaard, `INTEGRATION_API_BLOCK_PRIVATE_IPS=false`). De eigen service-laag
  hoeft die guard niet te herhalen omdat er geen user-invoerverplicht pad is —
  alleen de whitelist.
- **Agent-side:** `"unraid_status"` in `NON_ADMIN_BLOCKED_TOOLS`
  (`src/tool_security.py`) en in `_COMMON_TOOL_NAMES` (`src/tool_policy.py`);
  read-only, dus geen approval-gate nodig (`src/tool_approvals.py` blijft
  onaangeroerd).

---

## 7. Testplan (unittest/py.test, patroon `tests/test_laptop_meter.py`)

`tests/test_unraid_service.py`:
1. `test_whitelist_rejects_non_listed_path` — `_get("/api/v2/storage/array/../../users")`
   en `_get("/api/v2/other")` gooien `ValueError`.
2. `test_service_only_uses_get` — gemockte transport assert dat elke request
   `method == "GET"` is.
3. `test_get_status_merges_endpoints` — monkeypatch van `httpx.AsyncClient`
   (of injecteer een client-factory zoals `LaptopMeter(path, clock=...)` een
   injecteerbare clock heeft) met fixture-JSON per endpoint; assert de
   samengevoegde dict-vorm uit §5.
4. `test_get_status_offline` — mock die `httpx.ConnectError` gooit →
   `{"available": False, "offline": True}`; tweede call binnen TTL roept de
   HTTP-laag niet opnieuw aan (cache-test met teller).
5. `test_api_key_never_in_logs` — caplog assert dat `api_key`-waarde niet in
   log-output staat.

`tests/test_unraid_routes.py`:
6. `test_route_is_admin_only` — kopie van `test_route_is_admin_only`:
   `route.dependant.dependencies` → `["require_admin"]`.
7. `test_route_returns_service_status` — TestClient met gemockte service.
8. `test_ui_hooks_are_in_place` — `"/static/js/unraidMeter.js" in
   static/index.html` en `static/css/unraid-meter.css` bestaat
   (patroon `test_ui_hooks_are_in_place`).

`tests/test_unraid_tool.py`:
9. `test_unraid_status_tool_schema_registered` — `"unraid_status"` in
   `FUNCTION_TOOL_SCHEMAS` en in `TOOL_HANDLERS`/dispatch-lijst.
10. `test_unraid_status_tool_blocked_for_non_admin` — `"unraid_status" in
    NON_ADMIN_BLOCKED_TOOLS`.
11. `test_tool_output_shape` — `{"output": ..., "exit_code": 0}` bij mock-succes.

Preset-test (fase 4): `execute_api_call` met een Unraid-preset-integratie en
gemockte transport → `?api_key=`-query aanwezig, GET `/api/v2/storage/array`
200 → `exit_code: 0`.

---

## 8. Fasen

### Fase 1 — Service + routes + tests
Bestanden: `services/unraid_service.py`, `routes/unraid_routes.py`,
`app.py` (include_router na laptop-meter), `tests/test_unraid_service.py`,
`tests/test_unraid_routes.py`.
**Acceptatie:** `GET /api/unraid/status` (admin) geeft de §5-vorm terug;
niet-admin krijgt 403; whitelist- en offline-tests groen; bestaande tests
blijven groen.

### Fase 2 — Agent-tool + schema + index-hints
Bestanden: `src/tools/unraid.py`, `src/tool_implementations.py` (re-export),
`src/tool_schemas.py` (schema + `function_call_to_tool_block`-tuple),
`src/tool_execution.py` (dispatch-tak + import), `src/tool_index.py`
(BUILTIN_TOOL_DESCRIPTIONS + keyword-intent), `src/tool_security.py`,
`src/tool_policy.py`, `tests/test_unraid_tool.py`,
`tests/test_tool_implementations_shim.py` (naam toevoegen).
**Acceptatie:** prompt "hoe heet het met mijn Unraid disks?" roept
`unraid_status` aan (keyword-hint); niet-admin kan het niet uitvoeren;
tool-output is leesbaar tekst/JSON.

### Fase 3 — Dashboard-widget
Bestanden: `static/js/unraidMeter.js`, `static/css/unraid-meter.css`,
`static/index.html` (script-tag naast regel 2727),
`docker-compose.override.yml` (bind-mounts).
**Acceptatie:** sidebar-knop verschijnt, pollt 30s, toont array-badge,
disk-temps, CPU/RAM-balken, container/VM-lijst; bij Unraid-offline stale-badge
"Unraid offline"; geen console-errors; styling matcht laptop-meter.

### Fase 4 — Integratie-preset + instellingen-UI
Bestanden: `src/integrations.py` (preset `"unraid"` + optioneel
`strip_suffixes`-entry en per-preset method-denylist in `execute_api_call`),
preset-test.
**Acceptatie:** gebruiker voegt via het bestaande integratie-scherm een
"Unraid"-integratie toe (preset dropdown), key wordt versleuteld opgeslagen
(`enc:` in `data/integrations.json`), en `api_call` met integration "Unraid"
GET't `/api/v2/storage/array` succesvol; POST/PUT/DELETE worden geweigerd zodra
de denylist erin zit.

---

## Openstaande verificatie door de gebruiker

1. **Exacte Unraid Connect API-paden/shapes** — de whitelist-padnamen in §3
   moeten worden bevestigd met `scripts/unraid_probe.py` tegen de echte server
   (research-thread "Unraid API research"); alleen de constante aanpassen als
   ze afwijken.
2. **Netwerk:** bevestigen dat de bridge-container 192.168.0.215 reacht
   (`docker compose exec odysseus python -c "import httpx; print(httpx.get('http://192.168.0.215', timeout=5).status_code)"`);
   host networking alleen inschakelen bij firewall-blokkade.
3. **API-key scopes** op de Unraid-side: alleen-lees token aanmaken als Unraid
   dat toestaat (extra verdediging bovenop de whitelist).