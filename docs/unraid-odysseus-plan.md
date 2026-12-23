# Unraid-integratie — implementatieplan (GraphQL-first)

Dit plan **vervangt** het eerdere plan (PR #18) dat nog op REST-paden
(`Dashboard.php`, `docker_containers.php`, `vm_list.php`) was gebaseerd. Die
klassieke endpoints zijn onofficieel en niet-geverifieerd. De officiële Unraid
API (Unraid 7.2+) is **GraphQL** op `POST /graphql`, geverifieerd via
https://docs.unraid.net/API/ en https://docs.unraid.net/API/how-to-use-the-api/
(23-12-2026).

## Doel

Odysseus (deze app, draaiend in Docker op een laptop) leest en toont de status van
een lokale Unraid-server (`http://192.168.0.215`) via het LAN:

- **Dashboard-widget** in de sidebar: array-status, disk-temperaturen,
  CPU/RAM-gebruik, draaiende containers/VM's.
- **Agent-tool** zodat de local AI vragen als "hoe warm is mijn server?" kan
  beantwoorden.
- **Integratie-preset** zodat de bestaande generieke `api_call`-tool Unraid
  kan gebruiken.

**Strikt READ-ONLY**: geen destructieve acties, geen GraphQL-mutations, alleen
een vaste whitelist van lees-queries.

## 1) Architectuuroverzicht

```
┌─────────────────────────────── Unraid-server (192.168.0.215) ───────────────────────────────┐
│                                                                                              │
│   POST /graphql   (Unraid 7.2+, officiële API)                                              │
│   auth: header  x-api-key: <API key>                                                        │
└───────────────▲──────────────────────────────────────────────────────────────────────────────┘
                │ httpx (timeout 10s, bridge-network → LAN)
┌───────────────┴──────────────────────────────────────────────────────────────────────────────┐
│  UnraidService  (services/unraid_service.py — nieuw)                                         │
│                                                                                              │
│  • WHITELIST: query-id → vaste query-string (info, array, dockerContainers, …)              │
│  • POST alleen naar {UNRAID_URL}/graphql, host fixed                                        │
│  • errors-check: GraphQL-fouten komen als HTTP 200 met "errors"-lijst                       │
│  • TTL-cache (bv. 15s) per query-id → rate-limit-vriendelijk                                │
│  • offline-state bij httpx.Error / timeout                                                  │
└───────┬───────────────────────┬───────────────────────────────────┬──────────────────────────┘
        │                       │                                   │
   (a) REST-route          (b) agent-tool                     (c) integratie-preset
   /api/unraid/status      unraid_status                     "unraid"-preset in
   (routes/unraid_routes.py, (src/tools/system.py +           INTEGRATION_PRESETS
   Depends(require_admin))   tool_schemas/execution/index)    (src/integrations.py)
        │                       │                                   │
   static/js/unraid.js     FUNCTION_TOOL_SCHEMAS              api_call-tool
   (sidebar-widget,        + TOOL_HANDLERS                    (bestaande flow,
   laptopMeter-patroon)    registry                           read-only endpoints
                                                              in de preset-tekst)
```

Drie consumers, één service-laag. De whitelist leeft in de service: consumers
kunnen er niet omheen.

## 2) Whitelist-ontwerp

De service kent een vaste set read-only GraphQL-query's, elk onder een query-id:

| query-id           | GraphQL-query (bron: docs.unraid.net) |
|--------------------|----------------------------------------|
| `info`             | `query { info { os { platform distro release uptime } cpu { manufacturer brand cores threads } } }` |
| `array`            | `query { array { state capacity { disks { free used total } } disks { name size status temp } } }` |
| `docker_containers`| `query { dockerContainers { id names state status autoStart } }` |
| `memory`           | **te verifiëren** — veldnaam niet in de docs (zie §9) |
| `vms`              | **te verifiëren** — VM-query niet in de docs (zie §9) |

Forceer-mechanisme (alles in `UnraidService`, niet in de consumers):

1. **query-id → vaste query-string**: publieke API is alleen
   `service.query("array")` e.d. Er is geen methode die een willekeurige
   query- of variabele-string aanvaardt.
2. **Geen interpolatie**: de query-strings zijn moduleconstanten; geen
   f-strings met user input, geen GraphQL-variabelen.
3. **POST alleen naar `/graphql`**: de URL wordt vast opgebouwd als
   `UNRAID_URL.rstrip("/") + "/graphql"`; er is geen pad-parameter.
4. **Host fixed**: `UNRAID_URL` komt uit de geconfigureerde integratie/instelling
   (beheerder-set), niet uit een request of een AI-tool-call.
5. **Mutaties expliciet geweigerd**: de whitelist bevat uitsluitend
   `query {...}`-constanten; een code-review-regel + test ("willekeurige query
   of mutation geweigerd") bewaakt dit. Er wordt nooit een `mutation`-tekst
   gebouwd en `execute_api_call`-pad (c) krijgt in de preset-tekst alleen
   GET-achtige `POST /graphql`-query-instructies voor read-velden — de
   preset-tekst is richtlijnen voor de AI, de echte afdwinging zit in (a) en
   (b) via de service.

## 3) Bestands-per-bestands plan

### Nieuwe bestanden

| Bestand | Inhoud |
|---|---|
| `services/unraid_service.py` | `UnraidService`: whitelist-constanten, `query(query_id)` met TTL-cache, errors-check, timeout 10s, offline-state. Leest base-URL + API key uit de integratie-opslag (§4). |
| `routes/unraid_routes.py` | `setup_unraid_routes()` → `APIRouter(tags=["unraid"], dependencies=[Depends(require_admin)])` met `GET /api/unraid/status` die de service-aggregaat aanroept (patroon: `routes/laptop_meter_routes.py`). |
| `static/js/unraid.js` | Zelfstandige ES-module, 1-op-1 naar `static/js/laptopMeter.js`: knop in de sidebar vóór `#sidebar-user-bar`, escape-layer via `registerEscapeLayer` uit `escMenuStack.js`, 30s-poll, `visibilitychange`, stale-indicator, offline-state. |
| `static/css/unraid.css` | Stijl naar het voorbeeld van `static/css/laptop-meter.css`. |
| `tests/test_unraid.py` | Testplan §7, naar het voorbeeld van `tests/test_laptop_meter.py`. |

### Wijzigingen aan bestaande bestanden (gecheckt in deze branch)

| Bestand | Wijziging |
|---|---|
| `app.py` (rond regel 868–869) | Naast `app.include_router(setup_laptop_meter_routes())`: `from routes.unraid_routes import setup_unraid_routes` + `app.include_router(setup_unraid_routes())`. |
| `src/integrations.py` (`INTEGRATION_PRESETS`, regel 28) | Nieuwe preset `"unraid"`: `auth_type: "header"`, `auth_header: "X-Api-Key"`, plus een beschrijving met de read-only GraphQL-endpoint (`POST /graphql`) en de whitelist-query's. Fase 4. |
| `src/tools/system.py` | Nieuwe `do_unraid_status(content)` naast `do_api_call` (regel 709): roept `UnraidService.query()` aan, geen input die de query beïnvloedt. Fase 2. |
| `src/tool_schemas.py` | Nieuw entry in `FUNCTION_TOOL_SCHEMAS` (naast `api_call`, regel ~1119) voor `unraid_status` (parameterloos of alleen `section`-enum uit de whitelist). De dispatch-tak `elif tool_type in ("manage_tasks", …, "api_call", …)` (regel ~2363) krijgt `"unraid_status"` toegevoegd. Fase 2. |
| `src/tool_execution.py` | Nieuwe tak naast `elif tool == "api_call":` (regel ~2283–2286): `result = await dispatched(do_unraid_status(content))`. Fase 2. |
| `src/agent_tools/__init__.py` | `"unraid_status"` toevoegen aan `TOOL_HANDLERS`. Fase 2. |
| `src/tool_index.py` | Keyword-frozenset bij de api-intentie (regel ~508, waar `"home assistant"`, `"miniflux"` e.d. staan): `"unraid"`-trefwoorden toevoegen; eventueel eigen frozenset `{"unraid", "my server", "nas", "array"}` → `{"unraid_status"}`. Fase 2. |
| `src/tool_security.py` (`NON_ADMIN_BLOCKED_TOOLS`, regel 45) | `"unraid_status"` toevoegen: de Unraid-URL en -status is beheer-informatie, net als `api_call` al geblokkeerd is. Fase 2. |
| `src/tool_policy.py` (`_COMMON_TOOL_NAMES`, regel 75) | `"unraid_status"` toevoegen (alphabetisch, naast `"ui_control"`-achtige entries). Fase 2. |
| `static/index.html` (rond regel 2734) | Script-tag naast `<script type="module" src="/static/js/laptopMeter.js"></script>`: `<script type="module" src="/static/js/unraid.js"></script>`. Fase 3. |

Bewust **geen** wijziging aan `init.js`, `panels.js` of `tileManager.js` —
hetzelfde principe als de laptop-meter: de module placeert zichzelf inplace.

## 4) API-key opslag

- De key wordt opgeslagen als **integratie** via het bestaande pad:
  `src/integrations.py` + `src/secret_storage.py` (Fernet, `enc:`-prefix,
  `encrypt()` regel 57). De `api_key`-veld van een integratie is al versleuteld
  opgeslagen; Unraid volgt dat patroon 1-op-1.
- **Nooit** in logs of URLs: geen `?api_key=`-query-param (die bestaat niet
  eens in de officiële API — auth is uitsluitend de `x-api-key`-header), en
  `UnraidService` logt alleen query-ids en foutklassen, nooit headers.
- De bestaande integratie-CRUD-routes in `routes/auth_routes.py` (regel ~866:
  `GET/POST/PUT/DELETE /api/auth/integrations`, `POST .../test`) dekken het
  aanmaken/bijwerken; de frontend-render zit in `static/js/settings.js`
  (`initUnifiedIntegrations`, regel ~3176, lijst `#unified-integrations-list`
  in `static/index.html` regel ~2474, tab "Integrations").
- **Instellingen-UI-stap (Fase 4)**: de gebruiker voegt via Settings →
  Integrations een integratie toe met preset "Unraid", base-URL
  `http://192.168.0.215` en de API key (role: `guest` of `connect` volstaat
  voor read-only; `admin` af raden). De bestaande "test"-knop roept een
  goedkope whitelist-query (`info`) aan als verbindingstest.
- `UnraidService` zoekt bij elke aanroep de geconfigureerde Unraid-integratie
  op (zoals `do_api_call` `load_integrations()` doet) en leest daar base-URL +
  key uit; geen aparte setting nodig.

## 5) Dashboard-widget

1-op-1 naar het `laptopMeter.js`-patroon:

- **Sidebar-knop "Unraid"** met een compacte samenvatting (array-badge +
  gemiddelde temperatuur), ingeplaatst vóór `#sidebar-user-bar`
  (`sidebar.insertBefore(button, document.getElementById('sidebar-user-bar'))`).
- **Paneel** (`role="region"`, escape-layer, sluit bij outside-click/resize —
  zelfde code als laptopMeter):
  - **Array-status badge**: `started` (groen) / `stopped` (grijs/rood) uit
    `array.state`.
  - **Disk-temp tabel**: naam, status, `temp` per disk; regel oranje/rood bij
    drempel **≥ 45 °C** (constante `TEMP_WARN_C = 45`, drempel later eventueel
    instelbaar).
  - **CPU/RAM-balken**: CPU-identiteit/cores uit `info.cpu`; RAM-gebruik uit de
    (nog te verifiëren) memory-query — tot die er is toont het paneel een
    placeholder "geheugen: onbekend" in plaats van te gokken.
  - **Container/VM-lijst**: naam + `state`/`status` per container uit
    `dockerContainers`; VM-rijen zodra de VM-query is geverifieerd.
- **Polling**: `GET /api/unraid/status` elke **30 s** (rate-limit-vriendelijk,
  ruim boven het 3s-interval van de laptop-meter), pauze via
  `visibilitychange` zoals laptopMeter.
- **Offline-state**: als de service `available: false` meldt (Unraid niet
  bereikbaar/timeout), toont het paneel "Unraid niet bereikbaar" en de knop een
  gedimde staat; **stale-indicator** als de laatste succesvolle poll ouder is
  dan een paar polling-intervallen.

Voorbeeld van de response-vorm van `/api/unraid/status`:

```json
{
  "available": true,
  "stale": false,
  "array": {"state": "started", "disks": [{"name": "disk1", "status": "up", "temp": 34}]},
  "info": {"os": {"distro": "Unraid", "release": "7.x"}, "cpu": {"brand": "…", "cores": 8}},
  "memory": null,
  "containers": [{"names": ["…"], "state": "running"}],
  "vms": null
}
```

## 6) Beveiliging

- `Depends(require_admin)` op de hele router (patroon:
  `routes/laptop_meter_routes.py`), dus `/api/unraid/status` is admin-only.
- Alleen **GET-queries**: de whitelist bevat geen mutations; er wordt nooit een
  schrijvende GraphQL-operatie gebouwd.
- **Timeout 10 s** op de httpx-client; één faalt query faalt het deel van het
  paneel, niet de hele pagina.
- **Rate-limit-vriendelijk**: 30s-poll in de UI + TTL-cache (≥ 15 s) in de
  service, zodat meerdere consumers (paneel + agent) niet dubbel polsen.
- **GraphQL errors bij HTTP 200**: de service checkt altijd op een
  `errors`-sleutel in de response-body en treat die als fout (de docs:
  GraphQL-fouten komen als HTTP 200 met errors-lijst).
- **SSRF-guard**: `execute_api_call` doet al een `check_outbound_url`-check met
  private-IP-toelating; `UnraidService` bouwt de URL zelf vast uit de
  geconfigureerde integratie-URL, dus er is geen user-controlled host. De
  bestaande `INTEGRATION_API_BLOCK_PRIVATE_IPS`-semantiek laat 192.168.x.x
  (standaard) toe.
- `unraid_status` hoort in `NON_ADMIN_BLOCKED_TOOLS` (§3): alleen de beheerder
  mag de server-status opvragen via de agent.

## 7) Testplan (`tests/test_unraid.py`, patroon `tests/test_laptop_meter.py`)

Gemockte httpx-laag (monkeypatch van de client-constructor of een
`transport=`-injectie in `UnraidService`), geen echt netwerk:

1. **Whitelist-afwijzing**: `service.query("dropDatabase")` /
   `service.query("mutation { … }")` / een willekeurige query-string als
   query-id → `ValueError`/`{"error": …}` zonder dat er een HTTP-request
   plaatsvindt (mock telt 0 calls).
2. **Errors-bij-200**: gemockte response `{"data": null, "errors": [{"message": "…"}]}`
   met HTTP 200 → de service meldt de fout, geen rauwe data doorspeelt.
3. **Offline**: `httpx.ConnectError` / `TimeoutException` → `{"available": false}`
   zonder crash.
4. **TTL-cache**: twee directe `query("info")`-aanroepen → mock telt 1 HTTP-call;
   na cache-verloop (injecteerbare clock, zoals `LaptopMeter(path, clock=…)`)
   weer 2.
5. **Admin-only route**: `test_route_is_admin_only`-patroon —
   `setup_unraid_routes()`, route `/api/unraid/status` zoeken,
   `route.dependant.dependencies` → `["require_admin"]`.
6. **UI-hook-test**: `"/static/js/unraid.js"` komt voor in `static/index.html`
   en `static/css/unraid.css` bestaat (zoals `test_ui_hooks_are_in_place`).
7. **Tool-gedrag (Fase 2)**: `do_unraid_status` met kapotte/lege content
   negeert input en roept alleen whitelist-query's aan; niet-admin-uitvoering
   wordt geblokkeerd via `NON_ADMIN_BLOCKED_TOOLS`.

## 8) Fasen

### Fase 1 — UnraidService + `/api/unraid/status` + tests
- Bestanden: `services/unraid_service.py`, `routes/unraid_routes.py`,
  `app.py` (router-registratie), `tests/test_unraid.py`.
- Acceptatie:
  - [ ] `GET /api/unraid/status` geeft het §5-jsonobject voor een geconfigureerde
        Unraid-integratie; zonder integratie `{"available": false}`.
  - [ ] Willekeurige query/mutation geweigerd zonder HTTP-contact (test 1).
  - [ ] Errors-bij-200 en offline afgehandeld (tests 2–3).
  - [ ] TTL-cache werkt (test 4); alle tests groen.

### Fase 2 — Agent-tool
- Bestanden: `src/tools/system.py`, `src/tool_schemas.py`,
  `src/tool_execution.py`, `src/agent_tools/__init__.py`, `src/tool_index.py`,
  `src/tool_security.py`, `src/tool_policy.py`, tests.
- Acceptatie:
  - [ ] "Hoe warm is mijn Unraid?" via de local AI roept `unraid_status` aan
        en antwoordt met disk-temperaturen.
  - [ ] Tool is admin-only (`NON_ADMIN_BLOCKED_TOOLS`) en kan geen query kiezen
        buiten de whitelist.
  - [ ] Keyword-hints in `tool_index.py` triggeren de tool op "unraid"/"server".

### Fase 3 — Dashboard-widget
- Bestanden: `static/js/unraid.js`, `static/css/unraid.css`,
  `static/index.html` (script-tag).
- Acceptatie:
  - [ ] Sidebar-knop "Unraid" verschijnt vóór de user-bar; paneel toont
        array-badge, disk-temp-tabel (oranje ≥ 45 °C), CPU-balk,
        container-lijst.
  - [ ] 30s-poll, offline- en stale-state zichtbaar; escape-layer sluit het
        paneel; geen wijzigingen aan init.js/panels.js/tileManager.js.
  - [ ] UI-hook-test groen.

### Fase 4 — Integratie-preset + instellingen-UI
- Bestanden: `src/integrations.py` (preset `"unraid"`),
  `static/js/settings.js` (indien de preset-keuze daar aanpassing behoeft).
- Acceptatie:
  - [ ] Preset "Unraid" beschikbaar in Settings → Integrations met
        `auth_type: header`, header `X-Api-Key`; key versleuteld opgeslagen
        (`enc:`-prefix), niet in logs/URLs.
  - [ ] Test-knop doet een `info`-query als verbindingstest.
  - [ ] `api_call`-tool kan via de preset read-only GraphQL-query's doen
        (preset-tekst beschrijft alleen read-endpoints).

## 9) Open vragen voor de gebruiker

1. **Unraid-versie**: draait de server 7.2 of nieuwer? (< 7.2: de officiële
   GraphQL-API bestaat niet; dan is de Unraid Connect-plugin uit Community
   Apps nodig en zijn de klassieke endpoints alleen een niet-geverifieerde
   fallback.)
2. **Geheugen- en VM-veldnamen verifiëren**: de exacte veldnaam voor
   RAM-gebruik en de VM-query staan niet in de docs. Checken in de
   **/graphql-sandbox** (Settings → Management Access → Developer Options, of
   CLI `unraid-api developer --sandbox true`) of in Apollo Studio
   (https://studio.apollographql.com/graph/Unraid-API/variant/current/home).
   Tot die tijd: `memory`/`vms`-query's in de whitelist als "te verifiëren"
   gemarkeerd en het paneel toont een placeholder.
3. **API key aanmaken**: via Settings → Management Access → API Keys of CLI
   `unraid-api apikey --create`. Advies: role `guest`/`connect` (read-only),
   geen `admin`-key in Odysseus.

## Bronnen

- https://docs.unraid.net/API/ — GraphQL `POST /graphql`, `x-api-key`-auth,
  voorbeeldqueries, rate limiting, errors-bij-200.
- https://docs.unraid.net/API/how-to-use-the-api/ — keys aanmaken (UI + CLI),
  rollen, sandbox.
- https://studio.apollographql.com/graph/Unraid-API/variant/current/home —
  volledige schema-verkenning.