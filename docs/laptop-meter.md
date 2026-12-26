# Odysseus Companion (de laptop-meter)

Odysseus Companion is een klein hulpje dat op je Windows-laptop draait en die
meet: CPU, GPU en geheugen (RAM). Odysseus zelf draait in Docker en ziet alleen
het geheugen van WSL, niet dat van Windows en niet de GPU. Deze meter meet de
laptop rechtstreeks en schrijft elke 3 seconden de cijfers weg naar
`data/laptop-meter.json`, dat Odysseus kan inlezen. Daarnaast toont het een
icoontje met drie staafjes naast de klok op je taakbalk.

Je hebt alleen Python nodig (en `nvidia-smi` voor de GPU-cijfers; zonder
NVIDIA-GPU ontbreken simpelweg de GPU-regels). Administratorrechten zijn niet
nodig.

## 1) Installeren

Open PowerShell in de map van het project en draai:

```powershell
.\scripts\install-laptop-meter.ps1
```

Het script doet dan alles zelf:

1. Het stopt een eventueel al draaiend exemplaar van de meter.
2. Het meet één keer (`laptop_meter.py --once`) om te controleren of alles
   werkt; lukt dat niet, dan stopt het script met een foutmelding.
3. Het maakt een snelkoppeling "Odysseus Companion.lnk" in je
   Start-menu-map én in de map "Startup", zodat de meter bij elke aanmelding
   bij Windows automatisch again start.
4. Het start de meter meteen.

Klaar: je ziet het icoontje naast de klok verschijnen.

## 2) Gebruiken

- **Icoon**: drie staafjes (CPU, GPU, RAM) die live meegroeien met het
  gebruik. Worden CPU-geheugen van de GPU of RAM 90% of meer vol, dan kleurt
  het betreffende staafje oranje in plaats van blauw.
- **Muis erboven**: toont de exacte cijfers (CPU%, GPU%, RAM%, GPU-geheugen%).
- **Linksklikken op het icoon**: opent Odysseus in je browser
  (standaard `http://localhost:7011`; aan te passen met `--url`).
- **Rechtsklikken op het icoon**: toont een menu met dezelfde cijfers plus de
  knoppen "Open Odysseus" en "Stop Odysseus Companion".

- **Meldingen**: is een thread in Projects klaar, gestopt of moet je iets kiezen,
  dan toont Windows een melding. Een klik opent die thread. Je krijgt er geen als
  je de thread al open op je scherm hebt.
- **Wakker houden**: zolang er een thread werkt en de laptop aan de stroom hangt,
  valt hij niet in slaap. Het scherm mag wel uit. Doe je de laptop dicht, dan
  slaapt hij toch.

- **Wat draait er**: klik in Odysseus op de meter en dan op "See what is running".
  Je ziet per programma het geheugen, GPU-geheugen, de processor en de GPU, en wie een
  programma gestart heeft als dat nog te zien is. Ook lopende downloads staan er, met een
  balk. Alleen namen en cijfers gaan naar Odysseus, nooit de opdrachtregel van een programma.

- **Snelheidstest**: in de Cookbook, tab Laptop, meet "Run test" hoe snel het geladen
  model leest en schrijft, met 1 antwoord en met 2 tegelijk. De Companion zegt daarbij of
  het scherm aan is en of de laptop aan de stroom hangt. Zonder die twee is de GPU traag
  en telt de meting niet. Tijdens de test valt de laptop niet in slaap.

Meldingen en wakker houden zet je aan of uit in Odysseus, bij Settings, System, Laptop.

De meter meet door totdat je hem stopt. Er is maar één exemplar tegelijk actief;
een tweede start stopt zichzelf.

## 3) Stoppen

Rechtsklik op het icoontje naast de klok en kies **"Stop Odysseus Companion"**.
Het icoontje verdwijnt en het meten stopt.

Start je hem weer op? Open dan "Odysseus Companion" via het Start-menu (de
snelkoppeling die het installatiescript heeft gemaakt).

## 4) Verwijderen

Draai het installatiescript met de `-Remove`-optie:

```powershell
.\scripts\install-laptop-meter.ps1 -Remove
```

Dat stopt het draaiende exemplaar en verwijdert zowel de snelkoppelingen
(Start-menu en Startup-map) als het meetbestand `data/laptop-meter.json`.
Daarna is er niets meer van de meter op je PC terug te vinden.
