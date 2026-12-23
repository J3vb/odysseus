# Hoe de Projects-functie werkt

Deze uitleg gaat over `src/project_threads`: de code achter de "Projects"-functie in Odysseus.

## Het idee: één hoofdkchat, meerdere werknemer-threadjes

Een **project** is gekoppeld aan een bestaande git-repository op jouw computer (een map en een basisbranch). Binnen een project zijn er twee soorten chats:

- **De hoofdkchat (main chat)** praat met jou. Hij denkt mee, antwoordt op vragen en kijkt in de code, maar hij kan *zelf geen bestanden wijzigen*. Wil hij iets aan je code laten doen, dan start hij een **werknemer-threadje**.
- **Elk werknemer-threadje** krijgt één complete taak (titel + taakomschrijving) en werkt die in een **eigen kopie (clone)** van je code, op een eigen branch. Er werken er maximaal twee tegelijk; de rest wacht in de wachtrij.

Zodra een threadje stopt, krijgt de hoofdkchat automatisch een **rapport** (met status en samenvatting). Jij bekijkt de wijzigingen (bestanden + diff) en beslist zelf of je ze **merge** in je basisbranch. Niets wordt automatisch samengevoegd.

## Wat elk bestand doet

| Bestand | Taak in gewone taal |
|---|---|
| `models.py` | Kijkt welk model een chat mag gebruiken. Alleen **lokale** model-servers (o.a. llama.cpp) zijn toegestaan; API-/proxy-eindpunten worden geweigerd. Biedt ook een filter om API-sleutels uit het log weg te houden. |
| `context.py` | Maakt van de opgeslagen berichten een model-request dat in de contextwindow past. Bevat ook de **systeemprompts** voor de hoofdkchat en de threadjes, en de **projectinstructies en -overview** die de gebruiker kan instellen. |
| `git_ops.py` | Het enige bestand dat git aanroept — nooit het model zelf. Beveiligt git-aanroepen (schone omgeving, geen hooks, time-outs), maakt de clones voor threadjes, committeert wijzigingen en voert de merge uit met conflictcontrole. |
| `runner.py` | De motor. Start en stopt chats, doorloopt de model-stappen (vragen → tool-aanroep → antwoord → opnieuw), committeer automatisch na elke stap, stuurt rapporten terug en regelt de merge op goedkeuring van de gebruiker. |
| `store.py` | De opslag in SQLite: projecten, chats, berichten, tokengebruik en getoonde afbeeldingen/pagina's. Bewaakt ook een activity-log dat automatisch wordt opgeschoond en waarin **geheimen (API-keys, wachtwoorden) worden weggereageerd**. |
| `tools.py` | De enige gereedschappen die een chat heeft: bestanden lezen/zoeken/lijsten, bestanden schrijven/bewerken/verwijderen (alleen in threadjes), en `show_file` om een plaatje of pagina naast de chat te tonen. Geen shell, geen internet, geen e-mail. Alle paden worden afgeschermd tot één map; `.git`, `.env` en gevoelige bestanden zijn geblokkeerd. |

## Hoe het samenwerkt

1. **Je start een project** met een repo-map en basisbranch. Er wordt automatisch een hoofdkchat aangemaakt (`store.py`).
2. **Je stuurt een bericht** naar de hoofdkchat. De runner (`runner.py`) bouwt de prompt (`context.py`), lost het lokale model op (`models.py`) en doorloopt een loop van stappen: het model denkt, roept tools aan (`tools.py`), krijgt de uitkomsten terug, en gaat zo door tot het een eindantwoord geeft.
3. **De hoofdkchat start een threadje** met het `start_thread`-gereedschap. De runner maakt een git-clone van je code op een eigen branch (`git_ops.py`) en controleert of er genoeg schijfruimte is.
4. **Het threadje werkt aan de taak** in zijn clone, met lees- én schrijfgereedschappen. Na elke stap wordt alles automatisch gecommit. Er zijn limieten: maximaal 80 stappen per threadje (20 voor de hoofdkchat), en het model mag niet oneindig dezelfde stap herhalen.
5. **Het threadje stopt** (klaar, gestopt of fout). De runner committeer eventuele restwerk, zet de status en stuurt een rapport naar de hoofdkchat (`store.py`).
6. **Jij bekijkt de wijzigingen** (lijst van bestanden en diff) en keurt goed of af. Bij goedkeuring voert `git_ops.py` een veilige merge uit: alleen als de commit nog precies die is die je zag, en met conflictcontrole. Na een merge wordt de clone opgeruimd.
7. **De hoofdkchat kan** op elk moment de threadjes opvragen (`list_threads`, `read_thread`) en de projectoverview bijwerken (`update_overview`), zodat alle chats op de hoogte blijven van belangrijke beslissingen.

## Beveiliging in het kort

- Het model heeft **geen shell en geen netwerk**; alleen de bovenstaande file-tools.
- Alle bestandsoperaties blijven binnen één map; `.git`, `.env` en gevoelige paden zijn afgeschermd.
- Git draait in een schone, geforceerde omgeving (geen hooks, geen externe config).
- Sleutels en wachtwoorden worden uit het log gefilterd.
- Alleen lokale model-servers zijn toegestaan.
- Mergen gebeurt altijd op goedkeuring van de gebruiker, met bescherming tegen conflicten en tegen wijzigingen die intussen zijn doorgevoerd.
