# Unraid API research (Odysseus-integratie)

Onderzoek voor een READ-ONLY Unraid-integratie in Odysseus. Doel: Unraid-server
op `http://192.168.0.215` uitlezen via het LAN en tonen in een dashboard-widget:
array-status, disk-temperaturen, CPU-/geheugengebruik, draaiende containers/VM's.

> **Bronnen.** Geverifieerd op 23 december 2026 tegen de officiële
> Unraid-docs: https://docs.unraid.net/API/ ,
> https://docs.unraid.net/API/how-to-use-the-api/ en
> https://docs.unraid.net/API/cli/ . De klassieke/unofficial endpoints
> (sectie 2.2) komen uit community-kennis en zijn **niet** geverifieerd —
> die blijven gemarkeerd als "verifiëren". `scripts/unraid_probe.py` test
> beide sets op jouw server.

---

## 1. Hoe de Unraid API werkt (officieel, geverifieerd)

**Belangrijke correctie op eerdere aannames:** de officiële Unraid API is
**GraphQL**, geen REST. Er is géén `/api/openapi.json` en geen
`/api/system/disks`-stijl REST-pad. De API draait op het pad **`/graphql`**.

### Beschikbaarheid
- **Unraid 7.2+**: de API is ingebouwd in het OS, geen plugin nodig, actief
  vanaf opstarten. Instellingen: **Settings → Management Access → API**.
- **Ouder dan 7.2**: installeer de **Unraid Connect**-plugin uit Community
  Applications (geen Unraid Connect-login nodig voor lokaal gebruik).
- Onbekende versie? De probe toont of `/graphql` reageert; zo niet, dan is
  er een plugin nodig of is de server ouder dan verwacht.

### API key aanmaken
- WebGUI: **Settings → Management Access → API Keys** — bekijken, aanmaken,
  permissies/rollen beheren, intrekken/regenereren.
- CLI op de server: `unraid-api apikey --create --name <naam> -r <rollen> -p <permissies>`.
- Rollen: `admin` (volledig), `connect` (remote access), `guest`
  (**beperkt lees-toegang** — precies wat we read-only willen).

### Meesturen: alleen de header
De officiële API key gaat in een **header**:

```
x-api-key: JOUW_API_KEY
```

De documentatie toont géén `?api_key=`-query-optie voor de GraphQL API —
vergeet die niet; de query-parameter hoort alleen bij de klassieke
webUI-endpoints (indien überhaupt). Alternatieve auth voor de GraphQL API:
sessie-cookies (als je in de webGUI bent ingelogd) en SSO/OIDC.

**Aanbeveling:** header-only (`x-api-key`), key met `guest`-rol of
uitsluitend read-permissies.

### GraphQL sandbox (handig voor debuggen)
- WebGUI: **Settings → Management Access → Developer Options** →
  GraphQL Sandbox aan → playground op `http://SERVER_IP/graphql`.
- CLI: `unraid-api developer --sandbox true`.

### Voorbeeldqueries (letterlijk uit de officiële docs)

Systeeminfo (CPU, OS, uptime):

```graphql
query {
  info {
    os { platform distro release uptime }
    cpu { manufacturer brand cores threads }
  }
}
```

Array-status met disk-temperaturen:

```graphql
query {
  array {
    state
    capacity { disks { free used total } }
    disks { name size status temp }
  }
}
```

Docker-containers:

```graphql
query {
  dockerContainers { id names state status autoStart }
}
```

De volledige schema-verkenning kan in **Apollo GraphQL Studio**
(studio.apollographql.com, graph "Unraid API") — maar lokaal is
`/graphql`-playground of de probe eenvoudiger.

---

## 2. Kandidaat-endpoints

Legenda: ✅ **zeker (officieel, geverifieerd)** · ⚠️ **verifiëren**

### 2.1 Officiële GraphQL API (`/graphql`, POST met JSON-body)

| # | Methode | Pad | Query | Teruggeeft | Zekerheid |
|---|---|---|---|---|---|
| 1 | POST | `/graphql` | `info { os {...} cpu {...} }` | OS-info (platform, distro, release, uptime), CPU (merk, cores, threads) | ✅ |
| 2 | POST | `/graphql` | `array { state capacity disks { name size status temp } }` | Array-status, capaciteit, per-disk status + **temp** | ✅ |
| 3 | POST | `/graphql` | `dockerContainers { id names state status autoStart }` | Docker-containerlijst (naam, state, status) | ✅ |
| 4 | POST | `/graphql` | (schema: type `Config`, `Info`, `Array`, `Docker`, `Connect`) | Serverconfig, systeemstatus, docker-netwerken | ⚠️ exacte veldnamen checken in sandbox |
| 5 | POST | `/graphql` | VM-query (naam onbekend; docs noemen "Virtualization" niet expliciet) | VM-lijst | ⚠️ verifiëren — query-naam via `/graphql`-schema |

Opmerkingen:
- De docs noemen onder "Available schemas": **System information** (CPU,
  memory, OS), **Array management** (array-status, disk-status/health,
  parity), **Docker management** (containers, netwerken), **Remote access**.
  **Geheugengebruik** valt onder "System information" maar het exacte veld
  (bijv. `info { memory { ... } }`) staat niet in de voorbeeldqueries →
  **verifiëren** in de sandbox.
- **VM's**: de docs-pagina's noemen geen VM-schema → **verifiëren**;
  zo nodig via de klassieke `/vm_list.php` of het schema verkennen.
- GraphQL-fouten komen terug als `{"errors": [{"message": ...}]}` met HTTP
  200 — de probe detecteert dat.

### 2.2 Klassieke / unofficial endpoints (community-kennis, NIET geverifieerd)

| # | Methode | Pad | Teruggeeft | Zekerheid |
|---|---|---|---|---|
| 6 | GET | `/webGui/include/Dashboard.php` | Dashboard-JSON: array-status, CPU-gebruik, disk-temperaturen | ⚠️ |
| 7 | GET | `/webGui/include/Disks.php` | Per disk: temp, is_mounted, fs, size, free | ⚠️ |
| 8 | GET | `/webGui/include/ParityCheck.php` | Parity-check status | ⚠️ |
| 9 | GET | `/webGui/include/Notifications.php` | Notifications | ⚠️ |
| 10 | GET | `/webGui/include/Logs.php` | Syslog-fragment | ⚠️ |
| 11 | GET | `/docker_containers.php` | Docker: `container_list` (naam, state, CPU%, RAM) | ⚠️ |
| 12 | GET | `/vm_list.php` | VM-lijst: naam, state, vCPU, geheugen | ⚠️ |
| 13 | GET | `/webGui/include/Array.php` | Array-detail (encryptie, autostart) | ⚠️ |
| 14 | GET | `/update` | Update-pagina (Unraid-versie) | ⚠️ |

Deze endpoints accepteren de key als `X-API-Key`-header óf `?api_key=`
query (gedrag per versie → de probe test beide modi). Op Unraid 7.2+ is de
GraphQL API de voorkeursroute; de klassieke paden zijn alleen fallback.

---

## 3. Aanbevolen read-only whitelist

Voor de Odysseus-integratie (`UnraidService` + `/api/unraid/*`-routes):

**Primary (officieel):**
- `POST /graphql` — maar alleen met een whitelist van **query-namen** op de
  toepantszijde: `info`, `array`, `dockerContainers`, (plus VM-/memory-query
  na verificatie). Geen willekeurige GraphQL-queries doorsturen; mutations
  zijn in de API-code expliciet verboden (alleen de vaste read-queries).

**Fallback (klassiek, alleen GET):**
```
/webGui/include/Dashboard.php
/webGui/include/Disks.php
/webGui/include/ParityCheck.php
/webGui/include/Notifications.php
/docker_containers.php
/vm_list.php
```

Regels:
- Whitelist op pad-prefix + methode; POST alleen naar `/graphql` met vaste
  query, alle andere methoden (PUT/DELETE) geweigerd.
- Host fixed op de geconfigureerde Unraid-URL; geen redirects naar andere
  hosts volgen.
- API-key met `guest`-rol of read-only permissies aanmaken.

---

## 4. Beveiligingsoverwegingen

- **Key nooit in logs.** Key in de `x-api-key`-header, niet in de URL. In
  Odysseus: versleutelde `secret_storage`, nooit printen of in foutberichten
  echo'en. Het probe-script redigeert de key uit samples.
- **Rate limiting.** De officiële API **heeft ingebouwde rate limiting**
  (expliciet in de docs vermeld) — de widget moet 429/GraphQL-fouten netjes
  afhandelen. Poll-interval ~30-60 s plus een korte response-cache (5-10 s)
  in Odysseus blijft verstandig.
- **HTTPS vs. HTTP op het LAN.** Standaard HTTP; op vertrouwd LAN acceptabel
  voor read-only. Zelfondertekende certs via de bestaande `tls-trust`-afhandeling.
- **CORS** is niet relevant: Odysseus roept de API server-side aan.
- **GraphQL mutations = destructief.** De API kent mutations (o.a.
  array start/stop). De integratie stuurt uitsluitend de vaste read-queries
  en weigert alles wat geen query is.

---

## 5. Bridge-docker op Unraid: nodig of niet?

**Aanbeveling: nee — Odysseus spreekt de Unraid API rechtstreeks via het LAN.**

Odysseus (Docker op de laptop) en Unraid (192.168.0.215) staan op hetzelfde
LAN; poort 80/443 is voor Odysseus bereikbaar. De officiële API draait
ingebouwd op Unraid 7.2+ (of via de Unraid Connect-plugin), dus er is geen
extra draaiend deel nodig.

Een bridge is alleen zinvol als:
1. een firewall/VLAN de directe verbinding blokt, of
2. je de key centraal wil roteren zonder Odysseus-config, of
3. je later schrijvende acties achter een eigen audit-laag wil zetten
   (buiten scope: strikt read-only).

Test simpliciteit eerst: `scripts/unraid_probe.py` vanaf de laptop en, indien
nodig, uit de Odysseus-container. Werkt dat, dan is er geen bridge nodig.

---

## 6. Verificatie-checklist (op jouw server testen)

```bash
UNRAID_URL=http://192.168.0.215 UNRAID_API_KEY=<jouw-key> \
  python scripts/unraid_probe.py
```

- [ ] Unraid-versie: 7.2+ (API ingebouwd) of ouder (Unraid Connect-plugin)?
- [ ] `/graphql` reageert met de `x-api-key`-header (200 + data, geen 401)?
- [ ] Query `info { os {...} cpu {...} }` werkt — en welk veld geeft
      **geheugengebruik** (`memory`? in de sandbox checken)?
- [ ] Query `array { state ... disks { name size status temp } }` werkt —
      komt **encryptie-status** voor (anders: `/webGui/include/Array.php`?)?
- [ ] Query `dockerContainers { ... }` werkt; CPU/RAM **per** container
      beschikbaar (anders: `/docker_containers.php`)?
- [ ] VM-query: welke naam heeft het VM-schema (sandbox bekijken), of
      `/vm_list.php` als fallback?
- [ ] Klassieke endpoints: welke van `/webGui/include/*.php` bestaan nog op
      deze versie (probe toont ✓/✗ per pad)?
- [ ] Key-rol: `guest`-key aangemaakt met alleen read-rechten?
- [ ] Vanuit de Odysseus-container zelf: LAN-subnet bereikbaar?

Resultaten zijn de input voor fase 1 (`UnraidService` + `/api/unraid/*`):
alleen geverifieerde queries/paden komen in de whitelist en de tests.