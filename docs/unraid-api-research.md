# Unraid API research (Odysseus-integratie)

Onderzoek voor een READ-ONLY Unraid-integratie in Odysseus. Doel: Unraid-server
op `http://192.168.0.215` uitlezen via het LAN en tonen in een dashboard-widget:
array-status, disk-temperaturen, CPU-/geheugengebruik, draaiende containers/VM's.

> **Eerlijk over zekerheid.** Dit document is geschreven zonder internettoegang,
> vanuit kennis van de officiële Unraid API (docs.unraid.net, geïntroduceerd met
> Unraid 6.12/7.0) en de klassieke/unofficial endpoints die de community lang
> gebruikt. Elk endpoint is gemarkeerd als **zeker** (grote kans dat het exact
> klopt) of **verifiëren** (pad/vorm kan per Unraid-versie afwijken).
> `scripts/unraid_probe.py` loopt precies deze lijst af op jouw server en toont
> wat er werkt — dat is de bron van waarheid, dit document is de voorspelling.

---

## 1. Hoe een Unraid API key werkt

### Aanmaken
1. Log in op de Unraid webUI (`http://192.168.0.215`).
2. Ga naar **Settings → Management Access** (heet in oudere versies
   *Settings → Management → Access*; de exacte menu-naam is **verifiëren**).
3. Maak een nieuwe API key aan (naam + rechten). Unraid 7.0+ laat per key
   toe te kiezen welke scopes/rechten de key heeft — maak een key met
   uitsluitend **read**-rechten.
4. Kopieer de key direct: Unraid toont de waarde doorgaans maar één keer
   (**verifiëren**).

### Meesturen: header vs. query parameter
De officiële API key kan op twee manieren worden meegestuurd:

| Optie | Voorbeeld | Beoordeling |
|---|---|---|
| `X-API-Key` header | `X-API-Key: <key>` | **Aanbevolen.** Niet in URL's, dus niet in access-logs van nginx, niet in browserhistorie, niet in referer-headers. |
| `?api_key=<key>` query | `/api/...?api_key=<key>` | Werkt (ook voor de klassieke endpoints), maar de key belandt in server-logs en proxy-caches. Alleen gebruiken als een endpoint de header negeert. |

**Aanbeveling:** header-primary, query alleen als fallback en dan alleen over
HTTP op een geïsoleerd LAN. Het probe-script ondersteunt beide modi
(`--key-mode header|query|both`) zodat je kunt zien wat jouw server accepteert.

### Alternatief: sessie-cookie
De klassieke webUI-JSON endpoints (`/webGui/...`, `/docker_containers.php`
enz.) accepteren ook het inlog-cookie (`PHPSESSID`) via een normale login.
Voor Odysseus is een API key met read-rechten veiliger dan een wachtwoord in
secret_storage, dus de key is de eerste keuze.

---

## 2. Kandidaat-endpoints

Legenda: ✅ **zeker** · ⚠️ **verifiëren**

### Officiële Unraid API (docs.unraid.net, Unraid 6.12+/7.x)
De officiële API is een REST API onder `/api/`, met een OpenAPI-specificatie
die de server zelf serveert. Alles GET.

| # | Methode | Pad | Teruggeeft | Zekerheid |
|---|---|---|---|---|
| 1 | GET | `/api/` | Index/versie-info van de API (basisinfo) | ✅ |
| 2 | GET | `/api/openapi.json` | Volledige OpenAPI-specificatie — dé manier om op jouw server te zien welke endpoints bestaan | ✅ |
| 3 | GET | `/api/system/devices` | Apparaat-/disk-info (namen, maten, possible temperaturen) | ⚠️ |
| 4 | GET | `/api/system/disks` | Disk-status per apparaat (emissies, temp, state) — vorm kan afwijken | ⚠️ |
| 5 | GET | `/api/devices` | Alternatief pad voor apparaat-info | ⚠️ |
| 6 | GET | `/api/virtualizations/` | VM-lijst (naam, state) | ⚠️ |
| 7 | GET | `/api/virtualizations/docker/containers` | Docker-containerlijst via de officiële API | ⚠️ |
| 8 | GET | `/api/virtualizations/docker/containers/stats` | CPU/RAM per container | ⚠️ |
| 9 | GET | `/api/movements` | Mover-activity (array "in movement") | ⚠️ |
| 10 | GET | `/api/notification` | Meldingen/notifications | ⚠️ |

> **Belangrijk:** de officiële API dekt *niet alles*. Array-status (started/
> stopped, encryptie) en host-CPU/RAM zaten in eerdere releases niet in de
> officiële API; die haal je uit de klassieke endpoints hieronder. Check
> `/api/openapi.json` op jouw server voor de actuele stand.

### Klassieke / unofficial endpoints (community-standaard, Unraid 6.x → 7.x)
| # | Methode | Pad | Teruggeeft | Zekerheid |
|---|---|---|---|---|
| 11 | GET | `/webGui/include/Dashboard.php` | Dashboard-JSON: array-status, CPU-gebruik, CPU-temp, belading, uptime, disk-temperaturen | ✅ |
| 12 | GET | `/webGui/include/Disks.php` | Per disk: temp, is_mounted, fs, size, free | ✅ |
| 13 | GET | `/webGui/include/Flash.php` | USB-flash-gebruik | ⚠️ |
| 14 | GET | `/webGui/include/ParityCheck.php` | Parity-check status/percentage | ⚠️ |
| 15 | GET | `/webGui/include/Services.php` | Diverse services-status | ⚠️ |
| 16 | GET | `/webGui/include/Notifications.php` | Notifications-lijst | ⚠️ |
| 17 | GET | `/webGui/include/Logs.php` | Syslog-fragment | ⚠️ |
| 18 | GET | `/docker_containers.php` | Docker: `container_list` met per container naam, state, CPU%, RAM (en `dockerhub_*`-info) | ✅ |
| 19 | GET | `/vm_list.php` | VM-lijst: naam, state, vCPU, geheugen | ⚠️ |
| 20 | GET | `/webGui/include/Array.php` | Array-detail (encryptie, auto-start) — pad **verifiëren** | ⚠️ |
| 21 | GET | `/update` | Weergave van de update-pagina (bevat Unraid-versie) | ⚠️ |
| 22 | GET | `/webGui/include/Version.php` | Versie-info — **verifiëren** of dit pad bestaat | ⚠️ |

Opmerkingen:
- De klassieke endpoints zijn allemaal GET en READ-ONLY; destructieve acties
  bij Unraid gebeuren via POST met CSRF-token, en die doen we expres niet.
- `/docker_containers.php` en `/vm_list.php` zijn PHP-pagina's die JSON
  teruggeven wanneer je ze met een geldige key/sessie aanroept; de exacte
  JSON-vorm is per Unraid-versie gewijzigd → **verifiëren**.
- Unraid 7.x heeft het webUI-gedeel deels herzien; of alle
  `/webGui/include/*.php`-bestanden nog bestaan → **verifiëren** (de probe
  toont het per endpoint).

---

## 3. Aanbevolen read-only whitelist

Voor de Odysseus-integratie (`UnraidService` + `/api/unraid/*`-routes) alleen
deze paden toestaan, allemaal **GET**:

```
/api/
/api/openapi.json
/api/system/devices
/api/system/disks
/api/virtualizations/
/api/virtualizations/docker/containers
/api/virtualizations/docker/containers/stats
/api/notification
/webGui/include/Dashboard.php
/webGui/include/Disks.php
/webGui/include/ParityCheck.php
/webGui/include/Notifications.php
/docker_containers.php
/vm_list.php
```

Regels:
- Whitelist op **pad-prefix**, geen willekeurige URL's doorgeven (geen SSRF).
- Altijd GET; POST/PUT/DELETE worden geweigerd door de route-laag.
- Host fixed op de geconfigureerde Unraid-URL; geen redirects naar andere
  hosts volgen.

---

## 4. Beveiligingsoverwegingen

- **Key nooit in logs.** De key gaat in de `X-API-Key`-header, niet in de URL,
  zodat hij niet in access-logs terechtkomt. In Odysseus: opslaan via de
  bestaande versleutelde `secret_storage`, nooit printen, nooit in
  foutberichten echo'en. Het probe-script redigeert de key uit elke sample.
- **HTTPS vs. HTTP op het LAN.** Unraid serveert standaard HTTP; de webUI kan
  met een zelfondertekend certificaat op HTTPS. Op een geïsoleerd, vertrouwd
  LAN is HTTP acceptabel voor read-only dashboarddata; aanbeveling: probeer
  HTTPS eerst, val terug op HTTP, en wees je bewust dat de key in headers op
  HTTP mee reist. (Zelfondertekende certs: bestaande `tls-trust`-afhandeling
  in Odysseus hergebruiken.)
- **CORS** is niet relevant: Odysseus roept de API server-side aan (Python
  `urllib`/`httpx`), geen browser → geen preflight, geen CORS-headers nodig.
- **Rate limiting.** De dashboard-widget pollt elke ~30-60 s; dat is verwaarloos
  voor Unraid. Toch: in Odysseus een minimale poll-interval en een korte
  response-cache (5-10 s) zodat meerdere widgets/gebruikers niet elk een
  eigen request triggeren. Timeouts kort (3-5 s) zodat de widget niet hangt
  als Unraid offline is.
- **Fouten = geen data, geen acties.** Bij 401/403: key klopt niet of lacks
  rights → duidelijke melding in de widget, nooit automatisch opnieuw inloggen
  met wachtwoorden.

---

## 5. Bridge-docker op Unraid: nodig of niet?

**Aanbeveling: nee — Odysseus spreekt de Unraid API rechtstreeks via het LAN.**

Reden: Odysseus (Docker op de laptop) en Unraid (192.168.0.215) staan op
hetzelfde LAN; poort 80/443 van de Unraid webserver is voor Odysseus
gewoon bereikbaar. Een bridge-container op Unraid (bijv. een proxy die de
key beheert) voegt een extra draaiend deel toe zonder security-winst: de key
ligt er toch, en het aanroepen van Unraid-endpoints is al read-only.

Een bridge is alleen zinvol als:
1. een firewall/VLAN tussen laptop en server de directe verbinding blokt, of
2. je de key centraal wil roteren zonder Odysseus-config, of
3. je Unraid later uitbreidt naar *schrijvende* acties die je achter een
   eigen audit-laag wil zetten (buiten scope: strikt read-only).

Test eerst simpliciteit: `scripts/unraid_probe.py` vanaf de laptop (en, indien
nodig, uit de Odysseus-container: `docker exec <odysseus> python
scripts/unraid_probe.py`). Werkt dat, dan is er geen bridge nodig.

---

## 6. Verificatie-checklist (op jouw server testen)

Draai vanaf de laptop:

```bash
UNRAID_URL=http://192.168.0.215 UNRAID_API_KEY=<jouw-key> \
  python scripts/unraid_probe.py
```

En vink af wat werkt:

- [ ] `/api/` — bereikbaar + key geaccepteerd (200 i.p.v. 401)?
- [ ] `/api/openapi.json` — welke officiële endpoints bestaan op jouw versie?
      Noteer de exacte paden voor disks/system/virtualization.
- [ ] Array-status: komt `started`/`stopped` + encryptie voor in
      `/webGui/include/Dashboard.php`? Zo niet, welk endpoint levert dat
      (Dashboard vs. `/webGui/include/Array.php`)?
- [ ] Disk-temperaturen: per disk in `/webGui/include/Disks.php` en/of
      `/api/system/disks`? Welk veld heet `temp_*` op jouw versie?
- [ ] CPU/RAM host: `%cpu`/`load`-velden in Dashboard.php; RAM in KB of MB?
- [ ] Docker: `/docker_containers.php` → `container_list` met naam/state/CPU/RAM?
      En/of `/api/virtualizations/docker/containers`?
- [ ] VM's: `/vm_list.php` of `/api/virtualizations/`?
- [ ] Key-modus: accepteerde jouw server `X-API-Key`-header, `?api_key=`,
      of beide? (`--key-mode both` toont het verschil.)
- [ ] HTTPS: luistert Unraid op 443 met een geldig certificaat, of alleen HTTP?
- [ ] Vanuit de Odysseus-container zelf: is het LAN-subnet bereikbaar
      (Docker-bridge/NAT, firewall op Unraid)?

Resultaten van deze checklist zijn de input voor fase 1
(`UnraidService` + `/api/unraid/*`-routes): alleen endpoints die ✓ zijn,
komen in de whitelist en de tests.