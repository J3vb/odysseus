# Handleiding: laptop_meter.py — systeemmeting op Windows

## Wat doet het script?

Dit script meet hoe druk je Windows-laptop is — CPU, geheugen (RAM) en GPU — en
schrijft die cijfers elke 3 seconden weg naar een bestand:
`data/laptop-meter.json`.

Waarom is dat nodig? Odysseus draait in Docker en ziet alleen het geheugen van
WSL, niet dat van Windows zelf en al helemaal niet van de GPU. Dit helper­script
draait dus rechtstreeks op Windows en geeft Odysseus alsnog een goed beeld van
het echte systeemgebruik.

## Wat meet het precies?

- **CPU-gebruik** in procenten (en het aantal cores).
- **RAM-gebruik**: gebruikt en totaal, in megabytes, plus een percentage.
- **GPU**: naam, gebruik in procenten, videogeheugen (gebruikt/totaal in MB) en
  temperatuur, indien beschikbaar.
- **Geschiedenis**: per meetwaarde worden de laatste 100 meetpunten bewaard,
  zodat Odysseus een verloop kan tonen.

## Hoe meet het?

- **CPU**: via de Windows-functie `GetSystemTimes` (aangeroepen met `ctypes`)
  leest het script de idle-, kernel- en user-tijd. Door twee metingen uit elkaar
  te halen (elke 3 seconden) en het verschil te nemen, berekent het het
  CPU-gebruik. Let op: Windows telt idle-tijd mee in de kernel-tijd, dus het
  script corrigeert dat.
- **RAM**: via `GlobalMemoryStatusEx` leest het het totaal en het beschikbare
  fysieke geheugen; gebruikt = totaal − beschikbaar.
- **GPU**: door `nvidia-smi` aan te roepen (zonder extra venster) en de CSV-
  output te parsen. De eerste "echte" GPU wordt genomen; een eventuele NPU zonder
  geheugengegevens wordt overgeslagen. Is er geen `nvidia-smi` of geen GPU, dan
  is het GPU-veld simpelweg `null`.

Het resultaat wordt als compact JSON-nevenlijntje weggeschreven. Eerst wordt naar
een tijdelijk bestand geschreven en daarna hernoemd, zodat Odysseus nooit een
half geschreven bestand leest. Lukt dat niet (Odysseus leest op dat moment), dan
probeert de volgende meetron het opnieuw.

## Onderdelen

| Onderdeel | Rol |
|---|---|
| `read_cpu_times()` / `cpu_percent()` | CPU-tijd uitlezen en percentage berekenen |
| `read_ram()` | RAM-gebruik via Windows API |
| `read_gpu()` / `parse_gpu()` | GPU-gegevens via `nvidia-smi` |
| `build_stats()` | Alles samenvoegen plus geschiedenis bijhouden |
| `write_stats()` | Veilig wegschrijven naar JSON |
| `measure()` | De meetlus: elke 3 seconden meten en wegschrijven |
| `main()` | Commando-regel opties en optioneel tray-icon |
| `laptop_meter_tray.py` | Het icoontje naast de Windows-klok (drie staafjes voor CPU, GPU en RAM; hover toont cijfers, klik opent Odysseus, rechtermuisknop toont een menu met "Open Odysseus" en "Stop") |
| `install-laptop-meter.ps1` | Start het script nu en bij elke Windows-aanmelding; geen adminrechten nodig |

## Hoe gebruik je het?

**Snel testen (één meting, geen icoon):**

```
python scripts/laptop_meter.py --once
```

**Normaal gebruik met tray-icoon:**

```
python scripts/laptop_meter.py
```

of makkelijker, met automatische start bij inloggen:

```
powershell -File scripts/install-laptop-meter.ps1
```

Verwijderen weer: `.\scripts\install-laptop-meter.ps1 -Remove`

**Opties:**

- `--output PAD` — waar het JSON-bestand komt (standaard `data/laptop-meter.json`)
- `--url URL` — welke pagina het icoon opent bij een klik (standaard `http://localhost:7011`)
- `--no-icon` — meten zonder tray-icoon
- `--once` — één meting doen en stoppen

Het script vereist alleen Python op Windows; voor GPU-gegevens is daarnaast
`nvidia-smi` (NVIDIA-stuurprogramma) nodig. Er is maar één instantie tegelijk
mogelijk: een tweede start stopt stil.
