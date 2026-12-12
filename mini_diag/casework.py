"""Local diagnostic leads, conditioned on positive J1979 replies from one ECU."""
from datetime import datetime


DESCRIPTIONS = {
    "P0087": "Pressione carburante nel rail insufficiente",
    "P0088": "Pressione carburante nel rail eccessiva",
    "P0100": "Circuito del misuratore della massa d’aria",
    "P0101": "Portata aria fuori intervallo o incoerente",
    "P0102": "Segnale MAF basso",
    "P0103": "Segnale MAF alto",
    "P0106": "Pressione collettore o barometrica fuori intervallo o incoerente",
    "P0117": "Segnale temperatura refrigerante basso",
    "P0118": "Segnale temperatura refrigerante alto",
    "P0128": "Temperatura refrigerante sotto la temperatura di regolazione del termostato",
    "P0171": "Miscela magra, banco 1",
    "P0172": "Miscela ricca, banco 1",
    "P0174": "Miscela magra, banco 2",
    "P0175": "Miscela ricca, banco 2",
    "P0191": "Segnale pressione rail fuori intervallo o incoerente",
    "P0234": "Sovralimentazione eccessiva",
    "P0299": "Sovralimentazione insufficiente",
    "P0300": "Mancate combustioni multiple o casuali",
    **{f"P03{n:02d}": f"Mancata combustione, cilindro {n}" for n in range(1, 13)},
    "P0401": "Flusso EGR insufficiente",
    "P0402": "Flusso EGR eccessivo",
    "P0420": "Efficienza catalizzatore sotto soglia, banco 1",
    "P0430": "Efficienza catalizzatore sotto soglia, banco 2",
    "P0601": "Controllo della memoria interna della ECU",
    "P0602": "Errore di programmazione segnalato dalla ECU",
    "P0638": "Regolazione farfalla banco 1, intervallo o prestazioni",
    "P0639": "Regolazione farfalla banco 2, intervallo o prestazioni",
    "P2111": "Farfalla indicata bloccata aperta",
    "P2112": "Farfalla indicata bloccata chiusa",
    "P2563": "Segnale posizione regolazione turbo fuori intervallo o incoerente",
}


def descriptions(statuses):
    return {code: DESCRIPTIONS[code] for row in statuses if row["quality"] == "valido"
            for code in row.get("codes") or () if code in DESCRIPTIONS}


def observations(latest, readings):
    """Observations independent of the presence of a stored diagnostic trouble code."""
    notes = []
    ready = latest.get("0101", {})
    stored = latest.get("03", {})
    if ready.get("value") is not None and stored.get("value") is not None:
        gap = abs((datetime.fromisoformat(ready["utc"]) - datetime.fromisoformat(stored["utc"])).total_seconds())
        count = ready["value"]["stored_count"]
        if gap <= 10 and count != len(stored["value"]):
            notes.append({"title": "Conteggi guasti discordanti", "utc": max(ready["utc"], stored["utc"]),
                          "evidence": f"PID 01 · {count} dichiarati. Servizio 03 · {len(stored['value'])} letti a {gap:.1f} s.",
                          "check": "Ripeti Leggi guasti sulla stessa centralina e confronta gli orari delle due risposte."})
    for key, row in readings.items():
        if row.get("quality") != "valido":
            continue
        if key.startswith("06"):
            for test in row.get("test", []):
                if test["esito"] == "fuori dai limiti ECU":
                    notes.append({"title": f"Test di bordo MID {test['MID']} · TID {test['TID']}",
                                  "utc": row["utc"], "evidence": f"Misura {test['valore']:g}, limiti ECU "
                                  f"{test['minimo']:g}–{test['massimo']:g} {test['unita']}.",
                                  "check": "Identifica il monitor e le condizioni del test nella documentazione del veicolo."})
        if key in {"0103", "0170", "0171"}:
            for signal in row.get("signals", []):
                if signal["value"] in ("guasto segnalato", "Anello aperto, guasto rilevato", "Anello chiuso, anomalia nel feedback"):
                    notes.append({"title": signal["label"], "utc": row["utc"],
                                  "evidence": f"PID {key[2:]} · {signal['value']}.",
                                  "check": "Verifica se l’indicazione si ripete e confrontala con la memoria guasti."})
    return notes

# Checks run from available recordings to inspections and variant-specific measurements.
# PID numbers here only select fields already returned for freeze frame 00.
GUIDES = (
    ("Sovralimentazione", {"P0299", "P0234", "P2563"}, {"0C", "04", "0B", "33", "70", "71"},
     ("Tenuta del circuito aria", "Regolazione della pressione o segnale di posizione"),
     ("Confronta MAP e pressione atmosferica assolute a quadro acceso e motore spento, se disponibili.",
      "Controlla visivamente condotti e connettori accessibili a motore spento.",
      "Confronta richiesta e misura nello stesso canale con la procedura del costruttore.")),
    ("Aria aspirata e farfalla", {"P0100", "P0101", "P0102", "P0103", "P0106", "P0638", "P0639", "P2111", "P2112"},
     {"0C", "0B", "10", "11", "45", "4C", "6A", "6C"},
     ("Percorso dell’aria", "Segnale del sensore, cablaggio o comando dell’attuatore"),
     ("Confronta portata, regime e carico nella registrazione.",
      "Esamina manicotti e connessioni accessibili a motore spento.",
      "Confronta posizione e richiesta dello stesso attuatore con i dati tecnici della variante.")),
    ("Dosaggio della miscela", {"P0171", "P0172", "P0174", "P0175"}, {"03", "04", "05", "06", "07", "08", "09", "0C", "10"},
     ("Aria non misurata o misura aria incoerente", "Alimentazione o regolazione della miscela"),
     ("Identifica il banco dal codice e verifica le condizioni del fermo immagine.",
      "Confronta i correttori a breve e lungo termine dello stesso banco durante regolazione ad anello chiuso.",
      "Segui le verifiche di tenuta e alimentazione previste per quel motore.")),
    ("Mancate combustioni", {"P0300", *(f"P03{n:02d}" for n in range(1, 13))}, {"04", "05", "0C", "0D", "06", "07"},
     ("Accensione o iniezione, secondo il motore", "Apporto aria o compressione"),
     ("Verifica se il codice identifica un cilindro e se ricompare nelle stesse condizioni.",
      "Cerca altri codici di miscela, iniezione o accensione nella stessa ECU.",
      "Consulta la sequenza di controlli specifica per quel motore e cilindro.")),
    ("Pressione carburante", {"P0087", "P0088", "P0191"}, {"04", "0C", "0A", "22", "23", "59", "6D"},
     ("Alimentazione o regolazione della pressione", "Sensore o suo circuito"),
     ("Annota il regime e il carico associati al codice.",
      "Verifica unità e riferimento della pressione prima di confrontare obiettivo e misura.",
      "Usa la specifica del costruttore per interpretare lo scostamento registrato.")),
    ("Temperatura refrigerante", {"P0117", "P0118", "P0128"}, {"0C", "05", "0F", "46"},
     ("Circuito del sensore temperatura", "Andamento termico durante il riscaldamento"),
     ("Confronta refrigerante e aria dopo una sosta a motore freddo.",
      "Verifica se il segnale cambia gradualmente o presenta salti nei dati registrati.",
      "Confronta la curva con la procedura della specifica motorizzazione.")),
    ("Monitor del catalizzatore", {"P0420", "P0430"}, {"03", "04", "05", "0C", "14", "15", "18", "19"},
     ("Efficienza del sistema di post-trattamento", "Effetti di miscela, combustione o misura dei gas"),
     ("Verifica il banco interessato e gli eventuali codici di miscela o mancata combustione.",
      "Leggi lo stato del monitor e i risultati disponibili della stessa ECU.",
      "Confronta i segnali delle sonde nelle condizioni previste dal costruttore.")),
    ("Ricircolo gas di scarico", {"P0401", "P0402"}, {"04", "0B", "0C", "10", "2C", "2D"},
     ("Portata dei gas ricircolati", "Comando o misura del ricircolo"),
     ("Verifica quali segnali di comando e misura espone questa ECU.",
      "Confronta portata aria e comando EGR a regime e carico simili.",
      "Consulta i controlli previsti per la variante e le condizioni del monitor.")),
)


def assess(statuses, freeze):
    observed = {}
    for status in statuses:
        if status["quality"] == "valido":
            for code in status.get("codes") or ():
                observed.setdefault(code, []).append({"service": status["service"], "utc": status["utc"]})
    cases = []
    for title, codes, pids, hypotheses, checks in GUIDES:
        matched = sorted(observed.keys() & codes)
        if not matched:
            continue
        linked = sorted(set(matched).intersection(freeze.get("dtcs") or ()))
        fields = [f for f in freeze.get("fields", ()) if linked and f["pid"] in pids and f["quality"] == "valido"]
        cases.append({"system": title, "evidence": {c: observed.pop(c) for c in matched},
                      "hypotheses": hypotheses, "checks": checks, "freeze_codes": linked,
                      "freeze_fields": fields})
    if observed:
        cases.append({"system": "Verifica specifica del veicolo", "evidence": observed, "hypotheses": [],
                      "checks": ["Verifica codice, centralina e descrizione nella documentazione del costruttore."],
                      "freeze_codes": sorted(observed.keys() & set(freeze.get("dtcs") or ())), "freeze_fields": []})
    return cases
