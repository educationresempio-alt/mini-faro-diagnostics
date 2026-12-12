# Faro Diagnostics 0.7 · Diagnostica OBD multimarche

## Copertura

| Veicolo e protocollo rilevato | Letture locali | Livello di verifica |
|---|---|---|
| Autovetture e commerciali leggeri OBD-II/EOBD su CAN ISO 15765-4 | 11 e 29 bit, 250 e 500 kbit/s. PID correnti, MIL, memorie 03/07/0A, frame 00, monitor 06 e identificazione 09 nei formati implementati. | Prima connessione fisica sulla MINI R60 Cooper SD. Combinazioni CAN e nuove funzionalità verificate offline. |
| SAE J1850 PWM e VPW | Parametri 01, guasti emissioni e fermo immagine 02 se disponibili. Verifica del CRC e dell’indirizzo della ECU. | Entrambi provati con un trasporto simulato. Il decoder VPW riproduce anche l’esempio a due ECU del manuale ELM327. |
| ISO 9141-2 e ISO 14230-4 KWP con inizializzazione lenta o veloce | Stesse letture standard pre-CAN, con verifica del checksum e del formato dei messaggi. | Tre configurazioni provate offline dal collegamento fino all’esportazione. |
| Ibrida e ibrida plug-in | Servizi emissioni del propulsore termico esposti su uno dei protocolli precedenti. | Le misure della batteria di trazione richiedono una fonte specifica. |
| BEV, veicoli senza OBD-II emissioni, pesanti J1939, moto | Garage e importazione di file compatibili. | La lettura nativa per questi sistemi resta da convalidare. |
| ABS, airbag, ADAS e moduli proprietari | Risultati esterni consultabili come dati importati quando il formato è compatibile. | Ogni variante richiede specifiche autorizzate e una prova. |

Il Veepeak BLE+ dialoga con Windows tramite Bluetooth Classic RFCOMM. La risposta di identificazione del protocollo e almeno una bitmap valida 0100 sono i requisiti per abilitare la lettura. Su ISO 14230 Faro accetta i messaggi standard brevi indirizzati al tester. Sui protocolli pre-CAN accetta i record guasti standard con tre coppie, inclusa l’eventuale coda a zero. Formati diversi restano indisponibili. [Veepeak, compatibilità del BLE+](https://veepeak.com/products/obdcheck-ble-plus) · [ELM Electronics, manuale ELM327, pp. 38–43](https://www.elmelectronics.com/wp-content/uploads/2016/07/ELM327DS.pdf) · [CRC-8/SAE-J1850](https://reveng.sourceforge.io/crc-catalogue/1-15.htm#crc.cat.crc-8-sae-j1850)

Sui protocolli pre-CAN Faro interroga le memorie 03 e 07. Il servizio 0A dei guasti permanenti è riservato al CAN e resta indicato come «Non previsto» sugli altri protocolli. [ScanTool, ECU simulator, pag. 17](https://www.scantool.net/scantool/downloads/101/ecusim_2000-ug.pdf#page=17)

## Ricerca e scelte di progetto

| Esigenza | Come funziona in Faro |
|---|---|
| Capire cosa legge il veicolo collegato | La marca e il modello descrivono il profilo. Le bitmap di ciascuna ECU governano i sensori disponibili. Car Scanner documenta un profilo OBD generico e la scoperta per ECU. [FAQ Car Scanner](https://www.carscanner.info/faq/) |
| Vedere i guasti mentre si registrano i sensori | Un solo canale seriale alterna una lettura del monitor alla normale rotazione. La pausa predefinita è 15 secondi dalla fine di un ciclo. Si possono scegliere 5, 15, 30, 60 secondi o pausa. La durata effettiva dipende dalla latenza e dal numero di risposte. La schermata mostra il periodo misurato tra gli inizi dei cicli. [Car Scanner, velocità di acquisizione](https://www.carscanner.info/optimizing-connection-speed/) |
| Ricostruire un guasto intermittente | Ogni variazione conserva ECU, servizio, ora di osservazione e campioni della stessa ECU ricevuti nei cinque secondi precedenti con età esplicita. Il fermo immagine 00 appartiene invece al codice indicato dalla centralina. [Car Scanner, registrazione](https://www.carscanner.info/records/) · [SAE J1979](https://saemobilus.sae.org/standards/j1979_202505-e-e-diagnostic-test-modes) |
| Interpretare i codici | Il rapporto elenca evidenze, ipotesi e controlli, da quelli eseguibili sui dati registrati fino alle verifiche specifiche del costruttore. Otto gruppi coprono sovralimentazione, aspirazione/farfalla, miscela, mancate combustioni, pressione carburante, refrigerante, catalizzatore ed EGR. Le soglie dei monitor dipendono da veicolo e condizioni. Un codice sconosciuto conserva identificativo e fonte. [Esempi dei monitor Ford](https://www.fordservicecontent.com/Ford_Content/catalog/motorcraft/OBD_Operation_Summary_to_Gasoline_MY_2024_2025.pdf) |
| Confrontare i parametri nel tempo | Fino a quattro curve della stessa ECU condividono l’asse del tempo. Ogni grafico ha la propria scala e conserva fino a 90 campioni negli ultimi 60 secondi, con minimo, massimo e frequenza effettiva. Le interruzioni rimangono visibili. [OBDLink, grafici e diagnostica](https://www.obdlink.com/obd-apps/obdlink-app/) |
| Documentare due controlli successivi | Il rapporto JSON o HTML stampabile confronta i codici di due scansioni per ciascuna memoria. Conserva gli orari delle misure, i codici ripetuti e quelli comparsi o assenti alla seconda lettura. [Snap-on, confronto delle scansioni](https://www.snapon.com/display/3871/ZEESC336A-SOLUS-Legend-UM.pdf#page=60) |

## Uso del monitor

1. A veicolo fermo salva il profilo nel **Garage**, collega il Veepeak e accendi il quadro. Scegli **Connetti il Veepeak** e verifica protocollo e rispondente.
2. In **Monitor guasti** seleziona la ECU. Il primo valore valido è la base del confronto. Le letture successive segnalano codici comparsi o non più riportati nella stessa memoria, stato MIL e variazioni del conteggio dichiarato dalla ECU. Il controllo continua nel server locale anche cambiando scheda del browser.
3. Usa **Leggi guasti** per acquisire il fermo immagine. Durante le scansioni manuali e i profili guidati Faro sospende il controllo periodico. In **Marcia normale** lo mantiene attivo se abilitato, anche su ECU senza MAF con almeno un parametro del profilo. Le acquisizioni a tempo chiudono la connessione al termine.
4. **Monitor e cronologia JSON** esporta le ultime osservazioni di ogni memoria e gli ultimi 120 eventi per ECU. **Scansione JSON** conserva i dati della lettura manuale. Riaprendo la traccia puoi esportare tutta la cronologia ricalcolata dai frame. Nell’interfaccia sono visibili gli ultimi 12 eventi.
5. Per confrontare due registrazioni chiuse, ciascuna con una scansione manuale completa, scegli la più recente nell’archivio e la precedente come riferimento. Il confronto richiede stesso profilo salvato, stesso protocollo e stessa ECU. Identificativi VIN discordanti nelle risposte valide bloccano il confronto. In assenza di VIN il riferimento è il profilo dichiarato. Le registrazioni senza profilo restano consultabili singolarmente.

## Analisi anche in assenza di codici

Faro evidenzia un esito fuori dai limiti trasmessi dalla ECU per un test 06 con scala decodificata. Verifica inoltre le segnalazioni di errore nei dati di regolazione e segnala eventuali conteggi discordanti fra PID 01 e memoria 03 entro dieci secondi. I codici privi di una delle 41 descrizioni locali sono riportati con il loro identificativo.

Per valutare una variazione del MAF a veicolo fermo Faro cerca almeno cinque campioni distinti per segnale, associa i tempi entro 2,5 secondi, richiede velocità zero, regime positivo con escursione entro 50 rpm e MAP entro 2 kPa di escursione. Un’escursione di almeno 5 g/s suggerisce di ripetere la misura. Questi criteri di selezione servono a organizzare la prova. I limiti di funzionamento del costruttore dipendono dal motore. I risultati nell’archivio considerano l’intera registrazione. Il rapporto identifica separatamente gli eventuali dati del fermo immagine.

Lo zero richiede una risposta valida e vuota. Una risposta persa crea un intervallo senza evidenza e mantiene l’ora dell’ultima osservazione valida. L’orario di comparsa è quello della prima osservazione da parte di Faro. Un codice può comparire in più memorie. Un DTC permanente può rimanere presente anche dopo la riparazione finché la ECU non completa le verifiche pertinenti. [Bureau of Automotive Repair, permanent DTC](https://www.bar.ca.gov/arsc/newsletters/newsletter/fall-2019/permanent-diagnostic-trouble-codes)

Il pannello miscela mostra gli stati dei sistemi carburante e i correttori a breve e lungo termine dei banchi dichiarati, con unità e orari distinti. I byte di stato riservati restano visibili come valori grezzi. [Emtron, definizione del PID 03](https://docs.emtronaustralia.com.au/engine-management/index.print.html)

## Prova su un altro veicolo

Con il veicolo fermo annotare marca, modello, anno, motore e protocollo rilevato. Confrontare sulla stessa ECU lo stato della spia, i tre esiti delle memorie e l’eventuale fermo immagine con una lettura di riferimento disponibile. Un risultato negativo o assente si annota per quel singolo servizio. Conservare il JSONL sul PC e usare **Interrompi** al termine della prova. Per una registrazione durante un tragitto configurare l’acquisizione prima di partire e consultarla a veicolo fermo.

## Collaudo offline del 12 dicembre 2026

| Windows 11 Pro | Installazione pilota | Copia distribuibile |
|---|---|---|
| Python 3.15.2 | 145 test superati e 2 saltati | 135 test superati e 12 saltati |
| Logica JavaScript | 11 controlli superati | 11 controlli superati |
| Microsoft Edge 158 | 23 prove superate | 23 prove superate |

Due prove richiedono permessi di creazione dei collegamenti simbolici. Altre dieci usano i file privati della vettura pilota. Le prove in Edge comprendono gestione di più ECU, cambio di stato di un DTC, pausa del monitor, variazione del profilo, grafici con frequenza effettiva, confronto di due scansioni, esportazioni e larghezza di 390 pixel. Il trasporto è simulato. Il replay della registrazione della R60 è stato eseguito separatamente sul PC pilota. La validazione su vettura delle nuove funzioni è da completare.
