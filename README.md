# MINI Faro Diagnostics

Diagnostica locale per proprietari di MINI, con Veepeak OBDCheck BLE+ e Windows. Il garage conserva più profili vettura. Puoi leggere i guasti, vedere i parametri dichiarati dalla centralina e confrontare registrazioni sul tuo PC. Il programma funziona offline e usa la libreria standard di Python.

![Il garage di MINI Faro Diagnostics su Windows](docs/garage.png)

## Avvio

1. Scarica lo [ZIP di MINI Faro 0.6.0](https://github.com/educationresempio-alt/mini-faro-diagnostics/archive/refs/tags/v0.6.0.zip) ed estrailo in una cartella scrivibile. Occorre Python 3.10 o successivo.
2. Fai doppio clic su `AVVIA_MINI_WINDOWS.cmd`. Si apre una pagina locale nel browser. Per chiudere il server premi **Ctrl+C** nella sua finestra.
3. In **Garage** salva un profilo con modello e alimentazione. Puoi aggiungere anno e serie o usare il profilo generico.
4. Per la lettura OBD associa **VEEPEAK** nelle impostazioni Bluetooth di Windows. A vettura ferma e quadro acceso scegli **Connetti il Veepeak** e verifica quale ECU risponde.
5. In **Codici guasto** scegli **Leggi guasti**. Puoi filtrare gli stati, aprire il fermo immagine e scaricare il rapporto JSON. Per lavorare a vettura scollegata, scegli **Rileggi i guasti di una registrazione**, **Registrazioni** oppure **Apri la demo offline**.

## Cosa puoi leggere

| Veicolo o sistema | Funzioni disponibili |
|---|---|
| Benzina e diesel con EOBD/OBD-II su CAN ISO 15765-4 | Su ciascuna ECU rispondente, guasti emissioni memorizzati, pendenti e permanenti, spia motore, monitor, fermo immagine 00 e parametri standard disponibili. |
| Countryman R60 Cooper SD | Vettura pilota della prima lettura reale con Veepeak e Windows. Le nuove funzioni 0.6 sono collaudate offline. |
| Ibrida plug-in | Servizi emissioni della parte termica quando disponibili. Per i dati di trazione e batteria si possono importare registrazioni esterne. |
| Elettrica, MINI classica o veicolo senza CAN OBD supportato | Garage, demo, importazione CSV e analisi offline. La diagnostica specifica di trazione, batteria e protocolli storici resta da convalidare. |
| Centraline proprietarie BMW/MINI, ABS e airbag | La memoria specifica di questi moduli richiede definizioni verificate per la variante. Il programma non esegue scansioni di indirizzi. |

**Lettura dei guasti.** Le categorie 03, 07 e 0A mantengono ciascuna il proprio esito. Lo zero compare con una risposta valida e vuota. Una risposta assente o rifiutata resta indisponibile. Il rapporto associa ECU, ora, payload, stato MIL e parametri del fermo immagine. Le registrazioni 0.5 si possono riaprire senza modificarle. Il nome del veicolo proviene dal profilo attivo all’apertura della connessione.

**Registrazioni.** L’app importa CSV generici e i formati supportati di BimmerLink e Car Scanner. Conserva file originale, intestazioni, unità e provenienza. Per i motori che espongono i segnali pertinenti sono disponibili analisi di MAF, turbina e aspirazione e collaudo guidato. [Copertura e confronto con Car Scanner](docs/mini-coverage.md)

**Dati locali.** Le connessioni diagnostiche usano una lista chiusa di letture in `mini_diag/elm.py` e `mini_diag/live_pids.py`. Il programma non cancella DTC, non aziona componenti e non scrive sulla ECU. Tracce e CSV rimangono in `user_data/`. La traccia integrale può contenere il VIN. Il rapporto DTC omette l’identificazione VIN. Dossier e immagini firmware della vettura pilota restano nella relativa installazione privata.

## Sviluppo e prove

Dalla cartella estratta, su Windows:

```powershell
py -3 -m mini_diag serve --no-browser
py -3 tools/run_validation.py
py -3 tools/run_js_logic_test.py
```

La terza istruzione richiede Node.js solo per i test. Il test facoltativo di interfaccia usa Playwright ed Edge con `py -3 tools/browser_smoke.py --channel msedge`. Le prove usano archivi temporanei e, per il trasporto, una ECU simulata. I test che verificano proprio i sei file della vettura pilota vengono saltati nel checkout pubblico.

Progetto indipendente per la comunità MINI.
