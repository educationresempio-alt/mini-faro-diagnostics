# Faro Diagnostics

Diagnostica OBD-II/EOBD multimarche su Windows con Veepeak OBDCheck BLE+. Faro legge i guasti emissioni, segue le variazioni durante la sessione e le collega ai parametri della stessa centralina. Funziona sul tuo PC con la libreria standard di Python. Il progetto è nato come MINI Faro Diagnostics.

![Garage multimarche di Faro su Windows](docs/garage.png)

## Avvio

1. Estrai lo ZIP di Faro 0.7.0 per Windows in una cartella scrivibile. Occorre Python 3.10 o successivo.
2. Fai doppio clic su `AVVIA_MINI_WINDOWS.cmd`. Si apre una pagina locale nel browser. Per chiudere il server premi **Ctrl+C** nella sua finestra.
3. In **Garage** indica marca, modello, alimentazione e categoria, oppure usa il profilo generico. I profili MINI e le registrazioni delle versioni precedenti restano leggibili.
4. Associa **VEEPEAK** nelle impostazioni Bluetooth di Windows. A veicolo fermo e quadro acceso scegli **Connetti il Veepeak**, verifica il protocollo e seleziona la centralina rispondente.
5. Il **Monitor guasti** parte con la connessione. Mostra i codici memorizzati e pendenti, i permanenti su CAN, la spia motore e le risposte divenute indisponibili. Regola la pausa tra i cicli o sospendilo. Usa **Leggi guasti** per acquisire anche il fermo immagine.
6. In **Andamento in tempo reale** seleziona la vista motore, aria o correttori. Usa **Rapporto stampabile** per archiviare la scansione in HTML o stamparla in PDF dal browser. Per confrontare due scansioni concluse dello stesso veicolo apri **Rileggi i guasti di una registrazione**, scegli la più recente e poi il riferimento precedente.

## Diagnosi e copertura

- **Guasti intermittenti.** La cronologia registra ogni variazione e i campioni motore vicini per la stessa ECU. Il rapporto distingue prima osservazione, perdita del dato e ripresa. Per gli otto gruppi diagnostici coperti propone verifiche legate ai codici effettivamente ricevuti.
- **Veicoli compatibili.** CAN a 11/29 bit, SAE J1850 PWM/VPW, ISO 9141-2 e ISO 14230-4 KWP per autovetture e commerciali leggeri OBD-II/EOBD. Su ibridi compatibili si legge la parte termica. I servizi 06 e 09 sono previsti nel profilo CAN. Le prove fisiche disponibili riguardano la MINI R60 Cooper SD. [Matrice, metodo, fonti e collaudo per un’altra vettura](docs/obd-multimarche.md)
- **Altri veicoli e sistemi.** Analisi offline di CSV e registrazioni per veicoli senza il profilo emissioni supportato, elettrici, mezzi pesanti e moto. Diagnostica specifica di ABS, airbag, batteria di trazione e ADAS richiede copertura per la variante.
- **Registrazioni.** Importazione dei CSV generici e dei formati supportati di BimmerLink e Car Scanner. Il programma conserva il file originale. Restano disponibili le analisi di MAF, turbina e aspirazione, il confronto dei segnali e il collaudo guidato.
- **Dati locali.** Le richieste al veicolo sono limitate al catalogo di letture documentate. Tracce e CSV rimangono in `user_data/`. La registrazione integrale può contenere il VIN. I rapporti guasti omettono il VIN. I file e le analisi private della MINI pilota restano nella sua installazione.

## Sviluppo e prove

Dalla cartella estratta, su Windows:

```powershell
py -3 -m mini_diag serve --no-browser
py -3 tools/run_validation.py
py -3 tools/run_js_logic_test.py
```

La terza istruzione richiede Node.js solo per i test. Il test facoltativo di interfaccia usa Playwright ed Edge con `py -3 tools/browser_smoke.py --channel msedge`. Le prove usano archivi temporanei e, per il trasporto, una ECU simulata. I test che verificano proprio i sei file della vettura pilota vengono saltati nel checkout pubblico.

Progetto indipendente. La documentazione della versione MINI precedente resta disponibile. [Copertura 0.6](docs/mini-coverage.md)
