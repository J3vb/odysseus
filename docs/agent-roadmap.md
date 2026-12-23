# Agent-roadmap: Odysseus als persoonlijke agent

Roadmap voor Odysseus als persoonlijke agent die het hele netwerk, Unraid en
meer kan beheren. Praktisch document: wat het oplost en hoe het in de huidige
code past. Geen marketing.

## 1. Visie

Een agent die proactief meedenkt: die zelf monitort, zich meldt als er iets is,
herinnert wat de gebruiker eerder vertelde, en taken overneemt die nu via
Claude-subscriptions lopen. De gebruiker betaalt (bijna) niet meer per
chatdienst, omdat de zware modellen lokaal of via goedkope cloud-API's draaien
en de eenvoudige taken gratis op de eigen hardware blijven.

Het doel is niet "nog een chatbot", maar een agent die:

- zelf signaleert dat iets kapot is of aandacht nodig heeft;
- onthoudt wat er op het netwerk draait en wat de gebruiker wil;
- veranderingen veilig kan uitvoeren, met machtigingen en rollback;
- elke taak tegen de goedkoopste model laat die er nog werkt.

## 2. Vier lagen

### Laag 1 — Proactiviteit

De agent wacht niet tot hij wordt aangeroepen.

- **Health-monitors**: periodieke probes van services (Unraid, Docker
  containers, netwerk-apparaten, bestaande integraties) met drempels en
  herhaalde checks voordat er iets gemeld wordt.
- **Webhooks/triggers**: inkomende events (Unraid-alerts, Home Assistant,
  monitoring) starten of voeden een taak.
- **Notificatiekanaal naar telefoon**: meldingen komen op de telefoon, niet
  alleen in de browser. ntfy is de voorkeursroute.
- **Dagelijkse samenvatting**: wat er 's nachts is gebeurd, wat er openstaat,
  wat er aandacht vraagt.

### Laag 2 — Doorlopend geheugen

- **Automatisch vastleggen**: feiten, voorkeuren en gewoonten worden uit chats
  en acties getrokken zonder dat de gebruiker erom vraagt (nu: alleen als de
  agent of de gebruiker expliciet `remember` doet).
- **Doorzoeken**: het geheugen is searchable, ook over threads heen, en wordt
  meegestuurd naar nieuwe chats.
- **Netwerk-inventaris**: een levende lijst van apparaten en services — naam,
  IP, type, services, wie beheert het — die de agent zelf aanvult en bijwerkt.

### Laag 3 — Veilig netwerkbeheer

- **Per-apparaat machtigingen**: welke apparaten mag de agent bereiken, en met
  welke rechten (lezen, herstarten, config wijzigen)?
- **Actie-logboek**: elke netwerkactie wordt gelogd wie, wanneer, wat, met welk
  resultaat.
- **Dry-run-modus**: de agent toont eerst wat hij zou doen; de gebruiker keurt
  goed of laat het lopen.
- **Rollback-koppeling**: elke verandering heeft een undo (config-backup,
  oude staat), en de agent weet hem te gebruiken als het misgaat.

### Laag 4 — Model-router

- **Eenvoudige taken naar lokale modellen**: samenvatten, klassificeren,
  hertypen, kleine bewerkingen — gratis op eigen hardware.
- **Zware taken naar cloud**: architectuurbeslissingen, grote refactors,
  diepe research — naar de beste cloud-API die geconfigureerd is.
- **Usage-inzicht en kosten per taak**: hoeveel elke taak kostte (of
  bespaarde), per model en per project.

## 3. Wat er al is

| Onderdeel | Modules | Status |
|---|---|---|
| Project-threads met `run_command` | `src/project_threads/commands.py`, `box_server.py` | Draait; pytest/ruff/mypy/npm/git in eigen container, approval-modi `ask`/`approve`/`full` |
| Scheduled tasks | `src/project_threads/schedules.py`, `src/task_scheduler.py` | Draait; eenmalig, daily, weekdays, weekly |
| Thuisnetwerk-toegang | `src/project_threads/home.py`, `home_gate.py` | Draait; per project switches en keys, adressen via de user |
| GitHub-PR-flow | `src/project_threads/github.py`, `pulls.py`, `git_ops.py` | Draait; commits, PRs, busy-locks |
| Project-geheugen | `src/project_threads/memory.py`, `src/memory.py` | Draait; expliciete notes per project, searchbaar |
| Overview / thread-status | `src/project_threads/threads_view.py`, `recap.py` | Draait; main chat ziet stand van elke thread |
| Service health | `src/service_health.py` | Draait; één non-intrusieve rapportage (ChromaDB, SearXNG, email, ntfy, providers) |
| ntfy-integratie | `src/integrations.py`, `src/builtin_actions.py` | Draait; herinneringen kunnen via ntfy |
| Model-routing | `src/foreground_model_routing.py`, `src/model_profiles.py`, `src/endpoint_resolver.py` | Deels; fallback-keten bestaat, automatische router nog niet |
| Usage-statistiek | `src/local_usage.py`, `src/model_pricing.py` | Deels; lokale usage + cloud-prijzen apart, niet per taak |
| Webhooks (uitgaand) | `src/webhook_manager.py` | Draait; uitgaande POSTs op events, geen inkomende triggers |

## 4. Top 3

1. **Notificatiekanaal + health-monitors** — de agent die zelf meldt dat
   iets kapot is, is het grootste enkele stap van "chatdienst" naar "agent".
2. **Automatisch geheugen** — zonder automatische vastlegging is doorlopend
   geheugen alleen zo goed als de discipline van de gebruiker.
3. **Netwerk-inventaris** — de agent kan alleen veilig beheren wat hij kent;
   de inventaris is de basis voor machtigingen, dry-run en rollback.

## 5. Per feature: wat het oplost en hoe het past

### 5.1 Notificatiekanaal + health-monitors

**Lost op:** de agent ontdekt problemen nu pas als de gebruiker ernaar vraagt.
Een service valt 's nachts uit en de gebruiker merkt het ochtends.

**Hoe het past:**

- `src/service_health.py` is al het juiste uitgangspunt: één uniform
  rapport met `ok`/`degraded`/`down`/`disabled`, bounded wall-clock, geen
  secret-lek. Een monitor is een periodieke run hiervan plus een eigen
  drempel-logica ("3× down in 10 minuten → melden").
- Het ntfy-kanaal bestaat al (`src/integrations.py`, `reminder_channel` in
  `src/settings.py`); een monitor-pusher kan daar direct op bouwen.
- Voor inkomende triggers: `src/webhook_manager.py` is nu uitgaand. Een
  inkomende `/webhook/:id`-route (met eigen token per webhook) kan events
  voeden aan `src/task_scheduler.py` of direct een project-thread openen via
  `src/project_threads/schedules.py`-achtige logica.
- Dagelijkse samenvatting: een scheduled task (bestaande infrastructuur) die
  `service_health`-resultaten, open threads (`threads_view.py`) en het
  actie-logboek samenvat en via ntfy stuurt.

### 5.2 Automatisch geheugen

**Lost op:** feiten en voorkeuren gaan verloren tussen chats; de gebruiker
moet nu zelf (of de agent expliciet) notes wegschrijven.

**Hoe het past:**

- `src/project_threads/memory.py` heeft al `remember` met
  secret-scrubbing (`clean_note`, `find_secret`) en een limiet. Automatisch
  vastleggen is een extra stap na een chat: een goedkope extractie-run
  (geschikt voor een lokaal model — zie laag 4) die voorstellen doet die de
  gebruiker in de thread-view ziet met de keus goedkeuren of verwerpen.
- `src/memory.py` (MemoryManager) is al doorzoekbaar en atomic; het
  automatisch-voorgestelde notes kan daar in landen na goedkeuring.
- Gewoonten (bijv. "gebruiker werkt 's ochtends", "host X altijd op poort Y")
  verdienen een eigen type note of een kleine tabel, zodat de agent ze
  apart kan opvragen.

### 5.3 Netwerk-inventaris

**Lost op:** de agent weet niet welke apparaten er zijn, welk IP ze hebben en
wat hij er wel mag doen. Zonder inventaris is netwerkbeheer gokken.

**Hoe het past:**

- De adressen-list in `src/project_threads/home.py` (`clean_addresses`,
  per project switches en keys) is het kiem-mechanisme: een inventaris is een
  verrijkte versie hiervan — naam, IP, type, services, machtigingsniveau —
  die over projecten heen geldt, zoals de adressen nu.
- `home_gate.py` regelt wie mag; de inventaris wordt de bron van waaruit
  `home_gate` zijn permissies leest, zodat machtigingen per apparaat
  instelbaar zijn in één plek.
- Het actie-logboek (laag 3) hoort hierbij: elke `run_command` die via
  `commands.py` een thuisadres raakt, logt wat er gebeurde. De logs zijn nu
  alleen in de thread; een aparte append-only tabel (zoals `local_usage.py`
  zijn eigen sqlite-debt) maakt ze doorzoekbaar en onafhankelijk van
  thread-opschoning.
- Bronnen voor automatische aanvulling: bestaande scans in
  `src/project_threads/home.py`-omgeving, en later Unraid-API
  (zie `docs/unraid-api-research.md` en `docs/unraid-odysseus-plan.md`).

### 5.4 Model-router (ondersteunend)

**Lost op:** nu kiest de gebruiker (of de fallback-keten) het model; eenvoudige
taken betalen cloud-prijzen en zware taken lopen soms op een te klein lokaal
model.

**Hoe het past:**

- `src/foreground_model_routing.py` heeft al een expliciete routerings- en
  fallback-policy; een automatische router is een stap daarboven: taakclassificatie
  (lokaal, goedkoop model) → gekozen endpoint uit `endpoint_resolver.py`.
- `src/model_pricing.py` en `src/local_usage.py` geven de kostenkant; "kosten
  per taak" is een uitbreiding van `local_usage.py` met een taak-id per call,
  zodat usage per thread/project/taaktype te lezen is.
- `src/model_profiles.py` en `src/model_capabilities.py` bevatten al
  capaciteitsinformatie waar de router op kan beslissen (context window,
  tool-support, vision).

### 5.5 Veilig netwerkbeheer (ondersteunend)

**Lost op:** netwerkacties zijn nu ofwel geblokkeerd ofwel vol vertrouwen.

**Hoe het past:**

- De approval-modi in `src/project_threads/commands.py` (`ask`/`approve`/`full`)
  zijn het juiste mechanisme; dry-run is een vierde modus of een vlag per
  commando: toon de intentie (`src/action_intents.py` bestaat al als
  concept), wacht op goedkeuring, voer uit.
- Rollback: `home.py`-keys en Unraid-configs kunnen vóór een change
  back-uppen; de agent krijgt de back-up-pad in het actie-logboek mee, zodat
  "draai het terug" een bestaande actie is in plaats van een nieuwe.
- `src/tool_policy.py` en `src/tool_approval_scopes.py` bevatten al
  scope-beleid voor tools; per-apparaat machtigingen sluiten daar naturally
  bij aan.

## Volgorde

1. Notificatiekanaal + health-monitors (grootste winst, meeste hergebruik).
2. Netwerk-inventaris (basis voor alles veilig beheren).
3. Automatisch geheugen (werkt beter naarmate de agent meer context heeft).
4. Model-router en rollback-koppeling (versnellers zodra de eerste drie lopen).