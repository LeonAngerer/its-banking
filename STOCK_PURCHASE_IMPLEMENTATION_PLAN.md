# Stock Purchase – Umsetzungsplan (Abgleich Doku ↔ Code)

**Status:** Umgesetzt am 2026-12-08 (Code und lokale Markdown-Doku). Dieses Dokument bleibt als Umsetzungs-/Entscheidungsprotokoll erhalten; die ursprüngliche Planung und historischen externen Dateipfade sind nicht als aktueller Projektstatus zu lesen.
**Datum:** 2026-12-08  
**Ziel:** Die im Abgleich identifizierten Lücken/Abweichungen für den Use Case *Stock Purchase (BUY)* so planen, dass andere Agents sie konsistent umsetzen können.

## 1. Evidenzbasis

| Quelle | Typ | Aussage |
|---|---|---|
| `C:\Users\Student\Documents\GitHub\its-banking-doku\SequenceDiagram\Stock_Purchase_Sequence_Revised.drawio` | Doku/Diagramm (Plan) | Geplanter Ablauf: Preview, Quote via Market Data API, Confirm, atomare Transaktion, Locks, Rollback/Audit, StatementService.assignTransaction, Erfolgsmeldung inkl. „updated holdings“. |
| `C:\Users\Student\Documents\GitHub\its-banking-doku\ClassDiagram\Banking_ClassDiagram.drawio` | Doku/Diagramm (Plan) | Geplante Signaturen: `TransactionManagementService.buyStock(...)`, `StockMarketService.findStock/refreshPrice/calculatePurchaseValue`, `MarketDataGateway.getQuote`, `CustodyAccount.addPurchase/removeShares`, `StatementService.*`, `AuditService.recordAttempt`. |
| `C:\Users\Student\Documents\GitHub\its-banking-doku\UserStories\UserStories.docx` | Doku | Nur grobe Buy-Stocks-User-Story (kein Detailvertrag). |
| `C:\Users\Student\Documents\GitHub\its-banking-doku\Correctoins.txt` | Doku | Allgemeine Diagramm-Korrekturen offen; keine stock-spezifische Korrektur, aber Doku-Stand nicht als fehlerfrei annehmen. |
| `PROJECT_DECISIONS.md`, `PROJECT_OVERVIEW.md`, `PROPOSED_MODEL_CHANGES.md`, `AGENTS.md` | Repo-Doku | Verbindliche Projektentscheidungen: BUY-only, Adapter für Marktdaten, keine echte ATM/API, Custody ohne Cash, 1 erfolgreicher BUY pro Kunde+ISIN pro Europe/Vienna-Tag, Idempotenz, Atomik, Audit bei Rollback. |
| `banking/transactionmanagement/services.py`, `banking/stockMarket/*`, `banking/account/*`, `banking/statementsTransactionHistory/models.py` | Code (Ist) | Implementierter ATM- und Stock-BUY-Slice. |

**Konfliktregel:** User-reported Instructor Clarifications / `PROJECT_DECISIONS.md` > widersprüchliche Diagramm-Details. Diagramm-Abweichungen werden als Plan-/Dokukorrektur behandelt, nicht als stillschweigende Scope-Änderung.

## 2. Ist-Stand (relevant für Stock Purchase)

- End-to-end BUY funktioniert: Preview + Confirm (`stockMarket/views.py`, `templates/stockMarket/purchase.html`).
- `TransactionManagementService.purchase_stock()` prüft Besitz/Status, Request-ID, Tagesregel, Bestand, Preisänderung, Fonds; führt atomar Debit, Bestandsminderung, `PaymentOperation`, `StockTrade`, `PurchasedStock`, `Transaction`, Statement-Update und Success-Audit aus.
- Fehlerpfad: Finanzänderungen rollen zurück; Failure-Audit wird geschrieben.
- Tagesregel: per Kunde+ISIN+Kalendertag (Europe/Vienna), zusätzlich DB-Constraint `unique_daily_stock_buy_per_customer_isin`.
- Marktpreis: `MarketDataGateway`-Port + `DatabaseMarketDataAdapter` (konfigurierbar über `MARKET_DATA_ADAPTER`).
- Tests vorhanden: `stockMarket/tests.py` (Adapter/HTTP/Preview/Confirm/Bestand/Fonds) und weitere Service-Tests im Repo.

## 3. Lücken / Abweichungen (Planungsumfang)

### A. Muss für Plan-Konsistenz (fachlich sichtbar)
1. **Kein „updated holdings“/Kaufbestätigung mit Bestand nach Kauf.** Sequence verlangt Bestätigung + aktualisierte Holdings; Code zeigt nur Success-Message und Redirect auf Buy-Seite.
2. **Keine dedizierte Holdings-/Portfolio-Ansicht.** Custody-Bestände (`PurchasedStock`) sind nach Kauf nicht benutzerfreundlich einsehbar (nur implizit über DB/Admin).

### B. Soll für Design-/Doku-Konsistenz (strukturell)
3. **`StatementService` fehlt als eigener Service.** Statement-Auswahl/Erstellung/Update liegt direkt in `TransactionManagementService`.
4. **`AuditService` fehlt als eigener Service.** Audit wird direkt per `AuditEvent.objects.create` geschrieben (AGENTS erlaubt Shared Support unter Transactionmanagement, aber Diagramm nennt eigenen Service).
5. **Methoden-/Signaturabweichungen zum Klassendiagramm.** z. B. `buyStock` vs. `purchase_stock`, keine `CustodyAccount.addPurchase()`, keine `StockMarketService.findStock/refreshPrice/calculatePurchaseValue`-Namen, `getQuote`-Rückgabe als Objekt statt Tupel.
6. **Statement-Domänenmethoden sind Stubs.** `Statement.containsValueDate/addTransaction/calculateClosingBalance/close` sind unimplementiert.

### C. Doku-Konsistenz / Klärung
7. **Tagesregel-Text im Sequence-Diagramm ist uneinheitlich** („same-day custody/ISIN rule“ in Note vs. „daily ISIN“). Code/Decision: pro Kunde+ISIN+Europe/Vienna-Tag. Doku muss daran angepasst oder explizit als veraltet markiert werden.
8. **User Story ist zu grob** für Abnahme; detaillierte Akzeptanzkriterien fehlen im Doku.

### D. Bewusst außerhalb dieses Plans (nicht implementieren ohne neue Entscheidung)
- Stock-Verkauf (`sellStock`), Lot-Allokation beim Verkauf, Portfolio-Realtime-Exoten.
- Echte Markt-API/Provider, Credentials, Quote-Freshness-Policy über aktuelle DB-Adaptergrenze hinaus.
- Gebühren, Steuern, Fractional Shares.
- Automatische Bestands-Replenishment.
- Transfers/Deposits/Standing-Order-Ausführung.

## 4. Arbeitsplan (Work Packages)

### WP1 – Kaufbestätigung und Holdings-Ansicht (Priorität hoch)

**Ziel:** Nach erfolgreichem Kauf sieht der Kunde eine nachvollziehbare Bestätigung und seine aktuellen Holdings.

**Betroffene Stellen (geplant):**
- `banking/stockMarket/views.py` (neuer/erweiterter GET-Endpunkt oder Redirect mit Kontext; keine Finanzmutation)
- `banking/stockMarket/urls.py`
- `banking/stockMarket/templates/stockMarket/` (neues Template `confirmation.html`/`holdings.html` oder bestehendes Template erweitern)
- optional `banking/account/templates/account/accounts.html`/Navigation für Auffindbarkeit
- `banking/stockMarket/tests.py` (HTTP-Tests)

**Umsetzungsschritte:**
1. Read-only Holdings-Abfrage definieren: für eingeloggten Kunden alle nicht gelöschten CustodyAccounts + `PurchasedStock`-Lots (`remaining_quantity > 0` oder alle Lots, klar kennzeichnen) + Stock-Name/ISIN + Kaufpreis + Restmenge + `getRemainingCost()`/`getMarketValue()`.
2. Bestätigungsdaten nach erfolgreichem Confirm sichtbar machen: entweder über PRG-Redirect auf Detailseite (`?trade_id=...`/`operation=...`) oder über Session-Flash-Daten; **keine** sensiblen Daten in URL außer nicht-ratbarer ID. Nur eigene Daten des Kunden anzeigen (Ownership-Check).
3. UI-Text an Sequence angleichen: „Purchase confirmation“ + aktualisierte Holdings/Bestand. Bei Cancel/Fehler weiterhin klare Meldung.
4. Keine neue Finanzlogik einführen; View darf nur lesen.

**Akzeptanzkriterien:**
- Nach erfolgreichem BUY wird eine Bestätigungsseite oder ein klarer Bestätigungsbereich mit Kaufdaten angezeigt (Stock, ISIN, Menge, Ausführungspreis, Total, Settlement-Konto).
- Holdings/Bestände des Kunden sind sichtbar und aktualisiert.
- Ein Kunde kann keine fremden Trade-/Holdings-Daten sehen (404/403/leer).
- Bestehender Kaufablauf (Preview/Confirm/Cancel/Fehler) bleibt funktionsgleich.

**Tests:**
- HTTP: erfolgreicher Kauf -> Bestätigung/Bestand sichtbar.
- HTTP: fremder `trade_id`/Operation nicht abrufbar.
- HTTP: Kunde ohne CustodyAccount sieht leeren Zustand.

### WP2 – StatementService extrahieren (Priorität mittel)

**Ziel:** Statement-Verantwortung gemäß Komponentendesign kapseln, ohne Verhalten zu ändern.

**Betroffene Stellen:**
- neu: `banking/statementsTransactionHistory/services.py` (oder passend zur bestehenden Struktur)
- `banking/transactionmanagement/services.py` (Delegation)
- `banking/statementsTransactionHistory/models.py` (optional Methoden implementieren)
- Tests: bestehende Stock-Purchase-/ATM-Tests müssen grün bleiben; ggf. neue Statement-Service-Tests.

**Umsetzungsschritte:**
1. Minimal-API festlegen (an Diagramm orientiert, aber an Ist-Modell angepasst): z. B. `get_open_statement(account, value_date)`, `assign_transaction(tx)`/`add_posting(...)`, optional `close_statement(...)` nur wenn benötigt.
2. Bestehende Logik aus `_get_or_create_statement` und dem manuellen Statement-Update im TMS in den Service verschieben.
3. TMS ruft nur noch StatementService auf; Transaktionsgrenzen/Locks bleiben im TMS (TMS orchestriert). Kein neues Repository-Layer.
4. Entscheidung dokumentieren: ATM verlangt aktuell bestehendes Statement; Stock-BUY erstellt ggf. eines. Diese Differenz nur angleichen, wenn fachlich entschieden (siehe Offene Punkte).

**Akzeptanzkriterien:**
- Kein Verhaltenswechsel bei ATM/Stock-BUY.
- Statement-Logik liegt nicht mehr doppelt im TMS.
- Atomik/Locking bleibt erhalten.

**Tests:**
- Bestehende ATM- und Stock-Purchase-Tests unverändert grün.
- Neuer Test: StatementService findet offenen passenden Statement-Zeitraum.
- Neuer Test: fehlender Zeitraum verhält sich wie zuvor je Use Case (oder gemäß neuer Entscheidung).

### WP3 – AuditService kapseln (Priorität mittel)

**Ziel:** Audit-Aufrufe konsistent machen, ohne Audit-Semantik zu ändern.

**Betroffene Stellen:**
- neu: `banking/transactionmanagement/audit.py` oder `services/audit_service.py` (projektkonform entscheiden)
- `banking/transactionmanagement/services.py`
- optional `banking/account/views.py` (Profil-Update-Audit) nur wenn konsistent gewünscht.

**Umsetzungsschritte:**
1. Kleine API analog Diagramm: `record_attempt(actor, action, outcome, operation_id/request_id, related_obj, details)`.
2. Intern weiter `AuditEvent` nutzen; nie PIN/Passwort/Token in `details`.
3. Sicherstellen: Failure-Audits laufen weiterhin außerhalb des gerollten Finanz-Blocks.
4. Event-/Outcome-Namen stabil halten oder zentral definieren (keine stillen String-Drifts).

**Akzeptanzkriterien:**
- Alle bisherigen Audit-Events werden weiterhin geschrieben.
- Keine sensiblen Daten in Audit-Details.
- Failure-Audit überlebt Rollback.

**Tests:**
- Bestehende Tests für fehlgeschlagenen/erfolgreichen Kauf und ATM prüfen Audit-Events.

### WP4 – Diagramm-nahe Domänenmethoden ergänzen (Priorität niedrig/mittel)

**Ziel:** Design und Code lesbar angleichen, ohne bestehende funktionierende Pfade zu brechen.

**Betroffene Stellen:**
- `banking/transactionmanagement/services.py` (`buyStock`-Alias/Wrapper oder dokumentierte Namensentscheidung)
- `banking/stockMarket/services.py` (`findStock`/`refreshPrice`/`calculatePurchaseValue` als dünne Methoden, sofern sinnvoll)
- `banking/account/models.py` (`CustodyAccount.addPurchase()` optional)
- ggf. `banking/stockMarket/market_data.py` (nur wenn Signatur-Kompatibilität gebraucht wird; bestehendes `MarketQuote` beibehalten)

**Umsetzungsschritte:**
1. Keine breaking renames ohne Migrations-/Callsite-Check; bevorzugt additive, dünne Wrapper.
2. `CustodyAccount.addPurchase(...)` kann `PurchasedStock` erzeugen, aber muss dieselben Invarianten nutzen.
3. `buyStock`-Wrapper nur als delegierende Methode auf `purchase_stock` (oder umgekehrt) einführen; keine doppelte Logik.
4. Bei Namensabweichung, die bewusst bleibt, im Code-Dokstring/Projekt-Doku kurz begründen.

**Akzeptanzkriterien:**
- Bestehende Aufrufer/Tests unverändert lauffähig.
- Keine doppelte Geschäftslogik.
- Diagramm-Begriffe sind im Code auffindbar oder bewusst dokumentiert.

**Tests:**
- Unit-Tests für neue Wrapper/Methoden (klein).

### WP5 – Doku-Abgleich und offene Entscheidungen festhalten (Priorität hoch, parallel)

**Ziel:** Keine stille Drift zwischen Diagramm, Decisions und Code.

**Betroffene Stellen:**
- Repo: `PROJECT_OVERVIEW.md` / `PROJECT_DECISIONS.md` nur bei tatsächlicher Verhaltensänderung aktualisieren.
- Doku-Ordner (separat): `SequenceDiagram/Stock_Purchase_Sequence_Revised.drawio`, ggf. Klassendiagramm/UserStories.

**Umsetzungsschritte:**
1. Sequence-Diagramm korrigieren: Tagesregel eindeutig als „one successful BUY per customer per ISIN per Europe/Vienna calendar day“ formulieren.
2. Sequence-Diagramm an reale UI-/Service-Schnittstelle angleichen oder explizit als konzeptionell markieren (IBAN vs. ID, `buyStock`-Name, StatementService/AuditService als Komponenten).
3. User Story um Akzeptanzkriterien ergänzen (Preview, Preisänderung, Fonds/Bestand, Tageslimit, Idempotenz, keine Buchung bei Abbruch/Fehler).
4. `Correctoins.txt`-Punkte getrennt abarbeiten (nicht mit Stock-Purchase vermischen).

**Akzeptanzkriterien:**
- Diagramm und Decisions widersprechen sich nicht bei der Tagesregel.
- Abnahme kann gegen klare Kriterien geprüft werden.

## 5. Offene Entscheidungen (vor Umsetzung klären)

1. **Holdings-UI-Umfang:** Nur „eigene Lots“ oder auch berechneter Gesamtwert/aktueller Marktwert pro Position? (Marktwert ist im Modell berechenbar, aber „Portfolio-Wert“ war größerer Scope.)
2. **Statement-Verhalten vereinheitlichen:** Soll ATM künftig wie Stock-BUY fehlende Statements auto-anlegen, oder soll Stock-BUY auf bestehendes Statement bestehen? (Aktuell inkonsistent, aber beides funktioniert.)
3. **Service-Struktur:** Neue `services.py`-Dateien pro App vs. bestehende Einzeldatei-Struktur beibehalten? (Keine Architekturänderung, nur Modulstruktur.)
4. **Diagramm-Pflege:** Wer aktualisiert die `.drawio`/SVG im externen Doku-Ordner? (Repo-Agenten haben hier ggf. nur Lesezugriff.)

## 6. Vorgeschlagene Reihenfolge

1. **WP5 (Klärung/Entscheidung)** – Tagesregel-Text und Statement-Verhalten festziehen.
2. **WP1** – sichtbare Lücke schließen (Bestätigung/Holdings).
3. **WP2 + WP3** – interne Struktur an Komponentenplan angleichen, mit Tests absichern.
4. **WP4** – additive Diagramm-Namensangleichung.
5. Abschluss: Tests/`manage.py check`/Doku-Update.

## 7. Risiken / Guardrails

- **Kein Scope-Creep:** Kein Sell, keine echte API, keine Gebühren/Steuern/Fractionals.
- **Atomik nicht brechen:** Alle Finanzschritte bleiben in einer DB-Transaktion; Failure-Audit außerhalb des Rollbacks.
- **Keine neuen Geldflüsse:** Holdings-Views nur lesend.
- **Ownership strikt:** Kunde sieht nur eigene CustodyAccounts/Lots/Trades.
- **Idempotenz behalten:** `requestId`/`PaymentOperation`-Constraint nicht entfernen.
- **Tagesregel nicht abschwächen:** Per Kunde+ISIN+Europe/Vienna-Tag; DB-Constraint bleibt.
- **Keine Secrets loggen:** Keine PINs/Passwörter/Tokens in Audit/Logs.

## 8. Definition of Done (für diesen Plan)

- [ ] WP1 umgesetzt: Bestätigung + Holdings sichtbar und getestet.
- [ ] WP2/WP3 umgesetzt oder bewusst als „nicht benötigt“ dokumentiert (mit Begründung).
- [ ] WP4 umgesetzt (additiv) oder Namensabweichungen dokumentiert.
- [ ] WP5 erledigt: Diagramm/Entscheidung zur Tagesregel konsistent.
- [ ] `python manage.py test` für betroffene Apps grün.
- [ ] `python manage.py makemigrations --check` grün (keine unbeabsichtigten Modelländerungen).
- [ ] Projekt-Doku im Repo bei Verhaltensänderungen aktualisiert.
