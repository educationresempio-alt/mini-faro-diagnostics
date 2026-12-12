"""Prova la UI con Playwright, un browser Chromium e un archivio temporaneo.

Su Windows: python tools/browser_smoke.py --channel msedge
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
CSV_FILE = EXAMPLES / "ESEMPIO_long_sintetico.csv"
MAPPING_FILE = EXAMPLES / "ESEMPIO_long_mapping.json"
NOTE = "Collaudo Windows <campione sintetico> & unità"


@contextmanager
def simulated_server(directory):
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    from mini_diag.server import AppState, create_server
    from test_multibrand import ChangingAdapter
    from test_veepeak import simulated
    state = AppState(ROOT, directory)
    state.live, adapter = simulated(directory, ChangingAdapter(), interval=0.025)
    with create_server(state, 0) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_port), state, adapter
        finally:
            server.shutdown()
            thread.join(5)


def check_live(page, result, state, adapter, directory):
    checks = result["checks"]
    # This server uses a fresh loopback port and therefore a fresh browser garage.
    page.fill("#vehicle-model", "Countryman")
    page.select_option("#vehicle-powertrain", "Diesel")
    page.click("#vehicle-save")
    page.get_by_role("button", name="Diagnostica Veepeak").click()
    page.locator("#live-status").filter(has_text="Pronto").wait_for()
    assert adapter.commands == []
    assert "—" in page.locator("#turbo-values").inner_text()
    page.click("#live-connect")
    page.locator("#live-status").filter(has_text="Centralina rilevata").wait_for()
    page.locator("#turbo-values").filter(has_text="128 kPa").wait_for()
    page.locator("#throttle-values").filter(has_text="posizione relativa").wait_for()
    page.locator("#cal-values").filter(has_text="TESTCAL0001").wait_for()
    page.locator("#trend-grid").filter(has_text="Hz").wait_for()
    page.select_option("#trend-group", "air")
    assert 1 <= page.locator("#trend-grid canvas").count() <= 4
    assert "g/s" in page.locator("#trend-grid").inner_text()
    assert page.locator("#trend-grid canvas").first.evaluate("""c => {
        const rgba = c.getContext("2d").getImageData(0,0,c.width,c.height).data;
        return rgba.some((v,i) => i%4===0 && v===21 && rgba[i+1]===113 && rgba[i+2]===93);
    }""")
    checks.append("Andamenti multicanale, campioni ricevuti, frequenza e cambio vista aria")
    if (ROOT / "firmware" / "manifest.json").is_file():
        page.check("#pilot-compare")
        page.locator("#live-firmware").filter(has_text="6/6").wait_for()
    else:
        assert page.locator("#live-audit").is_hidden()
    checks.append("ELM simulato: connessione, dati turbo/farfalla e CAL ID per una ECU")
    page.select_option("#live-ecu", "7E9")
    assert "g/s" not in page.locator("#trend-grid").inner_text()
    assert "128 kPa" not in page.locator("#turbo-values").inner_text(), "Valore turbo attribuito alla seconda ECU"
    page.locator("#motor-values").filter(has_text=re.compile(r"2[.\s]?000 rpm")).wait_for()
    assert "TESTCAL0001" not in page.locator("#cal-values").inner_text(), "CAL ID attribuito alla seconda ECU"
    page.select_option("#live-ecu", "7E8")
    assert page.locator("#trial-start").is_disabled()
    page.check("#trial-confirm")
    assert page.locator("#trial-start").is_enabled()
    page.uncheck("#trial-confirm")
    assert page.locator("#trial-start").is_disabled()
    checks.append("Collaudo guidato: la fase resta bloccata fino alla conferma operatore")
    page.click("#live-snapshot")
    page.locator("#live-scan").filter(has_text="completata").wait_for()
    assert page.locator("#live-dtc-report").is_visible()
    with page.expect_download() as report_download:
        page.click("#live-dtc-report")
    report_path = directory / "rapporto_dtc.json"
    report_download.value.save_as(report_path)
    dtc_report = json.loads(report_path.read_text(encoding="utf-8"))
    assert dtc_report["ecu"] == "7E8"
    assert dtc_report["statuses"][0]["codes"] == ["P0299"]
    assert dtc_report["vehicle"]["model"] == "Countryman"
    assert "WMW12345678912345" not in report_path.read_text(encoding="utf-8")
    assert dtc_report["freeze_frame_00"]["fields"]
    assert dtc_report["read_only"]["ecu_written"] is False
    with page.expect_download() as downloaded:
        page.click("#scan-print")
    printable = directory / "stampa.html"
    downloaded.value.save_as(printable)
    html = printable.read_text(encoding="utf-8")
    assert "P0299" in html and "Fermo immagine" in html and "<script" not in html
    assert "WMW12345678912345" not in html
    checks.append("Rapporto HTML stampabile con evidenze, ipotesi e fermo immagine, privo di VIN")
    page.get_by_text("Readiness, freeze frame 00 e test dei monitor", exact=True).click()
    page.locator("#live-monitors").filter(has_text="P0299").wait_for()
    assert "entro i limiti ECU" in page.locator("#live-monitors").inner_text()
    assert "P0299" in page.locator("#turbo-values").inner_text()
    checks.append("ELM simulato: cambio ECU, stati DTC per ECU, report locale senza VIN, freeze frame e monitor")
    page.click("#live-faults")
    page.locator("#live-scan").filter(has_text="completata").wait_for()
    page.select_option("#fault-filter", "07")
    assert "P0299" not in page.locator("#live-dtc-codes").inner_text()
    page.select_option("#fault-filter", "03")
    page.locator("#live-dtc-codes").filter(has_text="P0299").wait_for()
    page.locator("#fault-history summary").click()
    page.locator("#fault-trace option:nth-child(2)").wait_for(state="attached")
    page.select_option("#fault-trace", index=1)
    page.locator("#fault-source option[value='7E8']").wait_for(state="attached")
    page.select_option("#fault-source", "7E8")
    page.click("#fault-replay")
    page.locator("#fault-replay-results").filter(has_text="P0299").wait_for()
    checks.append("Lettura mirata guasti, filtro per stato e rilettura dei frame CAN dal registro")
    adapter.pending_reply = "47 01 03 00"
    page.select_option("#fault-interval", "5")
    page.locator("#fault-alert").filter(has_text="P0300").wait_for()
    page.locator("#ecu-summary button").filter(has_text="7E9").click()
    assert page.locator("#live-ecu").input_value() == "7E9"
    assert "P0300" not in page.locator("#live-dtc-codes").inner_text()
    page.click("#live-notice")
    assert page.locator("#live-ecu").input_value() == "7E8"
    checks.append("Variazione su un’altra centralina e accesso diretto dal riepilogo")
    page.locator("#fault-assessment").filter(has_text="Mancate combustioni").wait_for()
    page.locator("#timeline-details summary").click()
    page.locator("#fault-events").filter(has_text="Comparsi: P0300").wait_for()
    with page.expect_download() as monitor_download:
        page.click("#fault-monitor-export")
    monitor_path = directory / "monitor.json"
    monitor_download.value.save_as(monitor_path)
    monitored = json.loads(monitor_path.read_text(encoding="utf-8"))
    assert monitored["statuses"][1]["codes"] == ["P0300"]
    assert any(e.get("added") == ["P0300"] for e in monitored["history"]["events"])
    page.select_option("#fault-archive-view", "monitor")
    page.click("#fault-replay")
    page.locator("#fault-replay-results").filter(has_text="Mancate combustioni").wait_for()
    page.set_viewport_size({"width":390, "height":844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    page.set_viewport_size({"width":1280, "height":900})
    page.select_option("#fault-interval", "0")
    page.locator("#poll-status").filter(has_text="In pausa").wait_for()
    checks.append("Monitor automatico, nuovo pendente con contesto, interpretazione, pausa ed esportazione dal vivo e da archivio")
    page.get_by_text("Segui un parametro della centralina", exact=True).click()
    page.select_option("#watch-choice", "12")
    page.click("#watch-start")
    page.locator("#watch-caption").filter(has_text="campioni visualizzati").wait_for()
    assert page.locator("#watch-chart").is_visible()
    page.select_option("#capture-profile", "idle")
    page.click("#capture-start")
    page.locator("#capture-status").filter(has_text="in corso").wait_for()
    assert page.locator("#live-snapshot").is_disabled()
    page.click("#live-stop")
    checks.append("Profilo Minimo via UI: lettura in corso, diagnostica completa sospesa e arresto")
    page.locator("#live-status").filter(has_text="interrotte").wait_for()
    assert "ultimo campione" in page.locator("#motor-values").inner_text()
    with page.expect_download() as event:
        page.click("#live-trace")
    path = directory / "prova_simulata.jsonl"
    event.value.save_as(path)
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert rows[-1]["event"] == "end" and any(row.get("tx") == "0170" for row in rows)
    assert any(row.get("source") == "7E9" and row.get("request") == "010C" for row in rows)
    with page.expect_download() as exported:
        page.click("#live-csv")
    csv_path = directory / "campioni_7E8.csv"
    exported.value.save_as(csv_path)
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        samples = list(csv.DictReader(stream))
    assert samples and {s["ecu"] for s in samples} == {"7E8"}
    checks.append("ELM simulato: parametro selezionato, grafico, arresto, traccia originale e CSV per ECU")
    page.locator("#intake-trace").focus()
    page.locator("#intake-trace option:not([value=''])").first.wait_for(state="attached")
    page.click("#intake-analyze")
    page.get_by_text("MAF dalla traccia", exact=True).wait_for()
    assert page.locator(".intake-plot").count() >= 1
    with page.expect_download() as downloaded:
        page.click("#intake-export")
    assert downloaded.value.suggested_filename.startswith("MINI_Analisi_")
    checks.append("Analisi della traccia ELM locale, grafico MAF, correlazioni ed esportazione JSON")
    page.click("#live-connect")
    page.locator("#live-status").filter(has_text="Centralina rilevata").wait_for()
    page.click("#live-faults")
    page.locator("#live-scan").filter(has_text="completata").wait_for()
    page.click("#live-stop")
    page.locator("#live-status").filter(has_text="interrotte").wait_for()
    page.locator("#fault-history summary").click()
    page.locator("#fault-history summary").click()
    page.locator("#fault-trace option:nth-child(3)").wait_for(state="attached")
    page.select_option("#fault-trace", index=1)
    page.locator("#fault-source option[value='7E8']").wait_for(state="attached")
    page.select_option("#fault-source", "7E8")
    page.select_option("#fault-archive-view", "scan")
    page.select_option("#fault-baseline", index=1)
    page.click("#fault-replay")
    page.locator("#fault-replay-results").filter(has_text="Ripetuti P0299").wait_for()
    with page.expect_download() as downloaded:
        page.click("#archive-print")
    compared = directory / "confronto.html"
    downloaded.value.save_as(compared)
    html = compared.read_text(encoding="utf-8")
    assert "Confronto con la registrazione" in html and "Comparsi · P0300" in html
    checks.append("Scansioni prima e dopo dello stesso veicolo e rapporto stampabile sulle memorie confrontabili")
    state.live.discover = lambda: []
    count = len(adapter.commands)
    page.click("#live-connect")
    page.locator("#live-status").filter(has_text="assente").wait_for()
    assert len(adapter.commands) == count
    assert "128 kPa" not in page.locator("#turbo-values").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    checks.append("Adattatore simulato assente: messaggio operativo, valori precedenti rimossi e layout mobile")


@contextmanager
def local_server(data_dir):
    command = [sys.executable, "-m", "mini_diag", "serve", "--no-browser",
               "--port", "0", "--data-dir", str(data_dir)]
    with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}) as proc:
        try:
            startup = []
            for line in proc.stdout:
                if line.startswith("Apri http://127.0.0.1:"):
                    yield line.strip().removeprefix("Apri ")
                    break
                startup.append(line)
            else:
                raise RuntimeError("Avvio del server fallito. " + "".join(startup))
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def download(page, fmt, directory):
    with page.expect_download() as event:
        page.click("#export-" + fmt)
    target = directory / event.value.suggested_filename
    event.value.save_as(target)
    return target.read_bytes()


def check_session(page, result, directory, screenshots):
    checks = result["checks"]
    page.locator("#version").filter(has_text=re.compile(r"Versione \d+\.\d+\.\d+")).wait_for()
    assert page.locator("#garage-heading").inner_text() == "Il tuo garage"
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=screenshots / "garage.png", full_page=True)
    assert page.get_by_text("SOLA LETTURA", exact=True).is_visible()
    page.fill("#vehicle-model", "Countryman")
    page.fill("#vehicle-year", "2013")
    page.select_option("#vehicle-powertrain", "Diesel")
    page.fill("#vehicle-variant", "R60 · N47")
    page.click("#vehicle-save")
    page.locator("#vehicle-summary").filter(has_text="Countryman").wait_for()
    assert page.evaluate("JSON.parse(localStorage.getItem('mini-faro-garage-v1')).vehicles[0].model_year") == 2013
    page.click("#vehicle-new")
    page.fill("#vehicle-model", "Aceman")
    page.select_option("#vehicle-powertrain", "Elettrica")
    page.click("#vehicle-save")
    page.reload(wait_until="networkidle")
    assert page.locator("#garage-heading").inner_text() == "Aceman"
    page.click("#overview-live")
    assert page.locator("#csv-file").is_visible()
    page.click(".nav[data-view='live']")
    assert page.locator("#live-connect").is_disabled()
    assert page.locator("#live-trial").is_hidden()
    page.click(".nav[data-view='overview']")
    page.select_option("#vehicle-select", index=1)
    assert page.locator("#garage-heading").inner_text() == "Countryman"
    checks.append("Garage persistente e cambio vettura: Aceman elettrica offline, Countryman con percorso OBD")
    page.click("#vehicle-new")
    page.fill("#vehicle-make", "Toyota")
    page.fill("#vehicle-model", "Corolla")
    page.select_option("#vehicle-powertrain", "Ibrida")
    page.click("#vehicle-save")
    assert page.locator("#garage-heading").inner_text() == "Toyota Corolla"
    assert "parte termica" in page.locator("#vehicle-coverage").inner_text()
    page.set_viewport_size({"width":390, "height":844})
    assert page.locator("#vehicle-save").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.set_viewport_size({"width":1280, "height":900})
    page.select_option("#vehicle-select", index=1)
    checks.append("Garage multimarche per ibrido e layout a 390 px")
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=screenshots / "overview.png", full_page=True)

    if (ROOT / "firmware" / "manifest.json").is_file():
        page.click("#overview-audit")
        page.wait_for_selector("#firmware-results:not([hidden])")
        assert page.locator("#firmware-table tr").count() == 6
        assert page.locator("#firmware-matrix tbody td").count() == 36
        checks.append("Audit locale dalla UI con sei file e matrice 6 × 6")
    else:
        assert page.locator("#overview-audit").is_hidden()
        assert page.locator("#firmware-results").is_hidden()
        checks.append("Checkout pubblico senza firmware: accessi al dossier pilota nascosti")

    page.click(".nav[data-view='sessions']")
    page.click("#demo-button")
    page.wait_for_selector("#session-body:not([hidden])")
    assert "DEMO" in page.locator("#session-kind").inner_text()
    assert page.locator("#signal-count").inner_text() == "9"
    demo_id = page.locator("#session-select").input_value()
    page.select_option("#requested-select", "boost_requested")
    page.select_option("#actual-select", "boost_actual")
    page.click("#pair-button")
    page.wait_for_selector("#pair-result:not([hidden])")
    pair = json.loads(page.locator("#pair-json").text_content())
    assert pair["matched_count"] == 121 and pair["diagnostic_conclusion"] is None
    pixels = page.evaluate("""() => {
        const c = document.getElementById('chart');
        const p = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        let n = 0;
        for (let i = 0; i < p.length; i += 4)
            if (p[i] === 36 && p[i+1] === 95 && p[i+2] === 229) n++;
        return n;
    }""")
    assert pixels > 50, "Traccia del grafico assente"
    checks.append("Demo sintetica con nove segnali, traccia su canvas e 121 coppie richiesto/effettivo")
    if screenshots:
        page.locator("#session-kind").evaluate("el => { el.scrollIntoView(); window.scrollBy(0, -75); }")
        page.screenshot(path=screenshots / "demo.png")

    page.get_by_text("Configurazione colonne facoltativa", exact=True).click()
    page.set_input_files("#mapping-file", MAPPING_FILE)
    page.locator("#mapping-name").filter(has_text=MAPPING_FILE.name).wait_for()
    page.set_input_files("#csv-file", CSV_FILE)
    page.click("#import-button")
    page.locator("#session-kind").filter(has_text="DATI IMPORTATI").wait_for()
    imported_id = page.locator("#session-select").input_value()
    assert imported_id != demo_id
    page.fill("#note", NOTE)
    page.click("#save-note")
    page.locator("#notes li").filter(has_text=NOTE).wait_for()
    checks.append("Importazione del CSV sintetico in formato long con mapping e annotazione")

    raw = CSV_FILE.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    assert download(page, "source", directory) == raw
    session = json.loads(download(page, "json", directory))
    assert session["raw_sha256"] == digest and session["source_kind"] == "imported"
    assert session["import_config"]["explicit_mapping"] == json.loads(MAPPING_FILE.read_bytes())
    assert session["notes"][0]["content"] == NOTE
    rows = list(csv.DictReader(io.StringIO(download(page, "csv", directory).decode("utf-8-sig"))))
    assert len(rows) == len(session["samples"]) == 6
    assert all(r["source_sha256"] == digest and r["source_kind"] == "imported" for r in rows)
    report = download(page, "html", directory).decode("utf-8")
    assert html.escape(NOTE) in report and digest in report
    checks.append("Quattro download verificati, con fonte identica per byte, SHA-256, mapping e nota")

    page.get_by_text("Confronta le statistiche di due sessioni", exact=True).click()
    page.select_option("#compare-first", demo_id)
    page.select_option("#compare-second", imported_id)
    page.click("#compare-button")
    page.locator("#compare-result").filter(has_text="mixed_demo_imported").wait_for()
    comparison = json.loads(page.locator("#compare-result").inner_text())
    assert comparison["mixed_demo_imported"] and comparison["warnings"]
    checks.append("Confronto delle sessioni con avviso di origine demo/importata")

    page.set_viewport_size({"width": 390, "height": 844})
    page.click(".nav[data-view='overview']")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    checks.append("Panoramica a 390 px senza scorrimento orizzontale")
    return imported_id


def check_empty_signal(page):
    raw = b"time_s,Regime [rpm],Segnale assente [rpm]\n0,800,\n1,900,\n"
    filename = "sintetico_con_assenze.csv"
    page.set_input_files("#csv-file", {"name": filename, "mimeType": "text/csv", "buffer": raw})
    page.click("#import-button")
    page.locator("#session-kind").filter(has_text=filename).wait_for()
    page.select_option("#signal-select", label="Regime (rpm)")
    page.locator("#signal-stats").filter(has_text="800").wait_for()
    page.select_option("#signal-select", label="Segnale assente (rpm)")
    assert "0 campioni" in page.locator("#chart-meta").inner_text()
    assert page.locator("#signal-stats").text_content() == ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", choices=("msedge", "chrome", "chromium"))
    parser.add_argument("--screenshots-dir", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "reports" / "browser_validation.json")
    args = parser.parse_args()
    if args.screenshots_dir and args.screenshots_dir.resolve().is_relative_to(ROOT / "firmware"):
        parser.error("Scegliere una cartella per le immagini esterna a firmware.")
    if args.output.resolve().is_relative_to(ROOT / "firmware"):
        parser.error("Scegliere un file rapporto esterno a firmware.")
    result = {"generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "platform": platform.platform(), "python": platform.python_version(),
              "status": "not_run", "checks": [], "page_errors": [], "external_requests": [],
              "not_executed": ["Veepeak", "vehicle acquisition"]}
    try:
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory(prefix="mini_ui_") as tmp, sync_playwright() as pw:
            directory = Path(tmp)
            data_dir = directory / "dati di prova"
            with pw.chromium.launch(channel=args.channel, headless=True) as browser:
                result.update(status="failed", browser=browser.version, channel=args.channel or "chromium",
                              playwright=version("playwright"))
                page = browser.new_page(viewport={"width": 1440, "height": 1000}, device_scale_factor=1)
                page.on("pageerror", lambda exc: result["page_errors"].append(str(exc)))

                def route(request):
                    if request.request.url.startswith(origin + "/"):
                        request.continue_()
                    else:
                        result["external_requests"].append(request.request.url)
                        request.abort()

                page.route("**/*", route)
                with local_server(data_dir) as origin:
                    page.goto(origin, wait_until="networkidle")
                    imported_id = check_session(page, result, directory, args.screenshots_dir)
                with local_server(data_dir) as origin:
                    page.goto(origin, wait_until="networkidle")
                    page.click(".nav[data-view='sessions']")
                    assert page.locator("#session-select option").count() == 2
                    page.select_option("#session-select", imported_id)
                    page.click("#load-session")
                    page.wait_for_selector("#notes li")
                    assert NOTE in page.locator("#notes").inner_text()
                    assert "DATI IMPORTATI" in page.locator("#session-kind").inner_text()
                    assert download(page, "source", directory) == CSV_FILE.read_bytes()
                    result["checks"].append("Nuovo processo server sullo stesso archivio: sessioni, nota e fonte rilette")
                    check_empty_signal(page)
                    result["checks"].append("Segnale senza campioni: rimosse le statistiche del segnale precedente")
                with simulated_server(directory / "diagnostica simulata") as (origin, state, adapter):
                    page.goto(origin, wait_until="networkidle")
                    check_live(page, result, state, adapter, directory)
                assert not result["page_errors"], result["page_errors"]
                assert not result["external_requests"], result["external_requests"]
        result["status"] = "passed"
    except Exception as exc:
        result["reason"] = f"{type(exc).__name__}: {exc}"
    output = args.output.resolve()
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return {"passed": 0, "failed": 1, "not_run": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
