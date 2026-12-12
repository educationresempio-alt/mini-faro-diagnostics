# Compatibilità diagnostica e controllo guasti

Questa scheda documenta la versione MINI Faro 0.6. Per protocolli precedenti al CAN, altre marche e monitor periodico dei guasti consultare la [matrice della versione 0.7](obd-multimarche.md).

## Dal profilo al risultato

Nel garage si sceglie una famiglia MINI, anche storica, oppure si scrive liberamente il modello. Ad ogni profilo corrisponde un identificativo locale. Le nuove acquisizioni conservano il profilo selezionato al collegamento. Il confronto guidato controlla anche questo identificativo, dato che auto diverse possono usare lo stesso indirizzo ECU. Le tracce precedenti restano leggibili come registrazioni prive di profilo.

| Profilo | Lettura da vettura | Percorso offline |
|---|---|---|
| Termico, OBD-II/EOBD su CAN | Veepeak BLE+ via Bluetooth Classic RFCOMM. La ECU deve rispondere alla lettura iniziale della bitmap 0100. | Replay dei frame, CSV e confronto dei segnali. |
| Ibrido plug-in | Servizi emissioni della parte termica dove disponibili. | Importazione di dati ulteriori prodotti da un’app compatibile. |
| Elettrico o MINI classico | Nessun profilo trazione, alta tensione o protocollo storico convalidato. | Archivio, demo e importazione. I comandi per motore al minimo sono nascosti. |
| R60 Cooper SD | Una vettura usata come banco prova ha risposto su CAN standard. | Il dossier privato è facoltativo. La distribuzione pubblica parte con un garage vuoto. |

Anno, modello e nome del motore sono informazioni dell’operatore. La compatibilità si misura separatamente per servizio e rispondente. L’adattatore supporta più protocolli di quanti questa applicazione abbia implementato. [Veepeak OBDCheck BLE+](https://veepeak.com/products/obdcheck-ble-plus) · [Famiglie MINI](https://www.mini.com/en_MS/home/new-family.html)

## Confronto con Car Scanner Pro

| Funzione documentata da Car Scanner | Implementazione in MINI Faro 0.6 |
|---|---|
| Un profilo OBD generico e profili specifici per singole famiglie | Si parte dal CAN standard. Le funzionalità proposte dipendono da alimentazione e segnali dichiarati. Un profilo del catalogo Car Scanner non autorizza comandi in Faro. |
| Lettura dei guasti e del fermo immagine | **Leggi guasti** interroga 03, 07, 0A e acquisisce MIL, readiness e frame 00 ove disponibili. La diagnostica completa continua a leggere anche informazioni ECU e risultati dei monitor. |
| Stato degli eventi e dei test incompleti | Le tre memorie standard hanno stati separati. I monitor incompleti compaiono nel pannello readiness. Faro non attribuisce stati storici o BMW a un codice standard. |
| Letture aggiuntive tramite profilo | Per BMW/MINI servono una fonte con diritto d’uso, variante ECU, servizi di sola lettura, definizioni e prove riproducibili. Fino alla convalida i dati esterni entrano come importazioni. |

Car Scanner documenta un profilo OBD generico per i modelli assenti dal suo elenco e, separatamente, aggiornamenti di profili come BMW F-body e MINI Cooper SE. Spiega anche perché un test ancora incompleto può comparire tra gli eventi. Le interfacce delle due app utilizzano le rispettive implementazioni. [FAQ Car Scanner](https://www.carscanner.info/faq/) · [Registro dei profili](https://www.carscanner.info/profile-database-changelog/) · [Stato dei test](https://www.carscanner.info/test-not-completed/) · [Funzioni dell’app](https://play.google.com/store/apps/details?id=com.ovz.carscanner)

## Come interpretare un rapporto

- **Memorizzato**, **pendente** e **permanente** indicano la memoria interrogata. Un codice può comparire in più memorie.
- **0 codici** richiede una risposta CAN positiva, completa e coerente con il conteggio dichiarato dalla ECU. Servizio non letto, risposta negativa, timeout o dati malformati hanno un esito distinto. Nel JSON i codici indisponibili valgono `null`.
- **MIL** riporta lo stato della spia dichiarato nel PID 01. Il conteggio della ECU riguarda i suoi guasti emissioni memorizzati.
- **Freeze frame 00** riporta il codice associato e i valori restituiti per quel frame e quella ECU. I valori live hanno una provenienza diversa.
- **Rilettura da archivio** ricalcola l’ultima scansione dai byte ricevuti. Un nuovo tentativo senza risposta sostituisce il vecchio risultato. Non invia nulla all’adattatore.

Le brevi descrizioni di alcuni codici standard sono indicazioni sul segnale o sistema interessato. Per collegare il codice al sintomo occorrono il fermo immagine, la documentazione della specifica variante e una misura di conferma. [Servizi diagnostici SAE J1979](https://saemobilus.sae.org/standards/j1979_201702-e-e-diagnostic-test-modes) · [Esempi dei monitor OBD pubblicati da Ford](https://www.fordservicecontent.com/Ford_Content/catalog/motorcraft/OBD_Operation_Summary_to_Gasoline_MY_2024_2025.pdf)

## Estendere la copertura

Per ogni nuova MINI si può provare a veicolo fermo il collegamento CAN documentato e conservare localmente modello, alimentazione, versione dell’app, protocollo accertato e stati dei servizi. Per abilitare un modulo specifico occorrono inoltre una definizione autorizzata della variante, la sua interpretazione, risposte valide di riferimento e test su dati anonimizzati. Il criterio di ammissione mantiene chiusa la lista delle richieste. Letture proprietarie BMW, memoria storica DDE e copertura ABS/SRS non sono state validate in questa versione.

## Collaudo Windows della versione 0.6.0

| Prova dell’11 dicembre 2026 | Esito |
|---|---|
| Checkout pubblico, senza dossier | 120 test Python superati su 132. Dieci test richiedono i file privati e due richiedono il permesso di creare collegamenti simbolici. |
| Installazione pilota con il dossier | 130 test Python superati su 132, con due prove sui collegamenti simbolici saltate. |
| Interfaccia su Windows 11 Pro | 11 controlli JavaScript e 17 prove in Microsoft Edge. Nessuna richiesta a servizi esterni dalla pagina durante le prove. |
| Collegamento durante questo collaudo | Trasporto ELM simulato. Il replay usa la stessa ricomposizione CAN del programma. La verifica fisica della nuova versione sulle singole MINI resta aperta. |
