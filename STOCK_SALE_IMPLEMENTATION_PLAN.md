# Stock Sale (SELL) – Umsetzungsplan

**Status:** Umgesetzt am 2026-12-08 (Code, Tests und lokale Markdown-Doku). Externe draw.io-Diagramme wurden bewusst nicht angepasst.  
**Datum:** 2026-12-08  
**Ziel:** Den Use Case *Aktienverkauf (SELL)* konsistent zum bestehenden Stock-BUY-Slice, zur Doku und zu den Projektregeln planen.

## 1. Evidenzbasis

| Quelle | Typ | Aussage |
|---|---|---|
| `C:\Users\Student\Documents\GitHub\its-banking-doku\ClassDiagram\Banking_ClassDiagram.drawio` | Doku/Diagramm (Plan) | `TransactionManagementService.sellStock(custodyIban, isin, quantity, confirmedPrice): StockTrade`; `CustodyAccount.canSell/removeShares/getQuantity/getPortfolioValue`; `StockTrade` BUY/SELL; `PaymentOperation` TRADE_SETTLEMENT. |
| `C:\Users\Student\Documents\GitHub\its-banking-doku\SequenceDiagram\Stock_Purchase_Sequence_Revised.drawio` | Doku/Diagramm (Plan) | Kein SELL-Sequence-Diagramm vorhanden; BUY-Ablauf dient als Prozessvorlage (Preview/Quote/Confirm, Locks, Atomik, Audit, Rollback). |
| `AGENTS.md` | Projektregel | Teilverkauf reduziert nur `PurchasedStock.remainingQuantity` (nie `purchaseQuantity`). Neuer SELL-`StockTrade` mit verkaufter Menge + Ausführungspreis. Referenziertes Girokonto gutschreiben, Posting atomar schreiben. Custody ohne Cash. Lot-Allokation/Verkaufspolicy/Replenishment/Fees/Taxes/Fractional Shares/Quote-Frische offen. |
| `PROJECT_DECISIONS.md` | Entscheidung | BUY umgesetzt; SELL außerhalb des bisherigen Slices. Gleiche Sicherheitsprinzipien. |
| `banking/transactionmanagement/services.py` | Code (Ist) | BUY-Flow mit `transaction.atomic()`, `select_for_update()`, Request-ID, Audit, Statement-Handling. |
| `banking/account/models.py` | Code (Ist) | `PurchasedStock.reduceQuantity()` vorhanden; `CustodyAccount` ohne `canSell/removeShares/getQuantity`; `CheckingAccount.credit()` vorhanden. |
| `banking/stockMarket/models.py` | Code (Ist) | `Stock.hasQuantity/decreaseQuantity/updatePrice` vorhanden; kein `increaseQuantity()`. |

**Konfliktregel:** User-reported Instructor Clarifications / `PROJECT_DECISIONS.md` > widersprüchliche Diagramm-Details. Neue Planungsentscheidungen unten sind als *user-confirmed planning decisions* markiert und bei Umsetzung in `PROJECT_DECISIONS.md` zu übernehmen.

## 2. User-bestätigte Planungsentscheidungen (Chat, 2026-12-08)

Diese Punkte waren im Design offen; für diesen Plan gelten folgende Entscheidungen:

1. **Lot-Allokation:** **FIFO** nach `purchase_date` (älteste Lots zuerst).
2. **Mehrere Lots:** Ein Verkauf darf mehrere Lots derselben ISIN in einer Aktion konsumieren.
3. **Trade-/Operation-Modell für Multi-Lot-Verkauf:** **Eine Verkaufsaktion = ein `PaymentOperation` + ein SELL-`StockTrade` (Gesamtmenge) + ein Credit-Posting** auf dem Referenz-Girokonto; die betroffenen `PurchasedStock`-Lots werden in FIFO-Reihenfolge reduziert.  
   *Begründung:* Passt zum aktuellen Schema (`StockTrade.paymentOperation` ist OneToOne; `PurchasedStock` ist nicht an `StockTrade` gekoppelt) und hält die Buchung atomar/nachvollziehbar.
4. **Bank-Inventar:** Beim SELL wird `Stock.quantity` erhöht (Bank kauft Bestand zurück), symmetrisch zur BUY-Logik.
5. **Tagesregel:** Die bestehende BUY-Tagesregel bleibt **nur BUY**-spezifisch; SELL wird dadurch nicht blockiert.
6. **Preis/Quote-Flow:** Gleich wie BUY: Quote über `MarketDataGateway`, Preview zeigt Preis/Total, Confirm nur bei unverändertem `expected_price`.
7. **Menge:** Nur ganze Stückzahlen (`int > 0`), keine Fractional Shares.
8. **Statement bei fehlendem Zeitraum:** Wie BUY auto-anlegen (Trade-Settlement), wenn kein passendes offenes Statement existiert.
9. **Gebühren/Steuern:** Keine Gebühren/Steuern im Slice.
10. **UI-Umfang:** Eigene „Sell stocks“-Seite analog Buy + Holdings-Übersicht (ISIN, verfügbare Restmenge, Lots).

## 3. Zielverhalten (Soll)

### 3.1 Benutzerflow

1. Kunde öffnet **Sell stocks**.
2. System zeigt nur eigene, nicht gelöschte CustodyAccounts (mit aktivem, eigenem Referenz-Girokonto) und verfügbare Holdings (Restmenge > 0) pro ISIN/Lot.
3. Kunde wählt CustodyAccount, ISIN/Position und ganze Stückzahl, klickt **Review sale**.
4. System holt Quote über `StockMarketService.get_quote()` / `MarketDataGateway`, berechnet Total (`price * quantity`, auf 2 Dezimalstellen für Geldbetrag), zeigt Preis, Total, Settlement-Girokonto und betroffene FIFO-Lots/Restmenge an. **Keine Mutation.**
5. Kunde bestätigt zum angezeigten Preis.
6. Service führt atomaren Verkauf aus und zeigt Bestätigung + aktualisierte Holdings.

### 3.2 Fachliche Regeln

- Nur eigener Kunde, eigenes CustodyAccount, eigenes Referenz-Girokonto; beide nicht gelöscht.
- `quantity` ist ganze Zahl > 0.
- Verfügbare Menge = Summe `remaining_quantity` aller nicht verkauften Lots der gewählten ISIN im gewählten CustodyAccount; Verkauf nur wenn ausreichend.
- FIFO: Lots nach `purchase_date` aufsteigend (bei Gleichstand stabile Sekundärordnung, z. B. `id`) reduzieren.
- `PurchasedStock.reduceQuantity()` darf `purchaseQuantity` nie verändern.
- Ausführungspreis kommt aus Quote; bei Preisänderung gegenüber `expected_price` ablehnen.
- Girokonto erhält Gutschrift (`credit(total)`). CustodyAccount hält kein Cash.
- `Stock.quantity` wird um verkaufte Menge erhöht.
- `PaymentOperation.kind = TRADE_SETTLEMENT`; `StockTrade.type = SELL`.
- Audit bei Erfolg/Fehler/Abbruch; Failure-Audit überlebt Rollback.
- Request-ID idempotent.

## 4. Technischer Plan (Work Packages)

### WP-S1 – Domain/Model-Erweiterungen (klein, additiv)

**Betroffene Stellen:**
- `banking/account/models.py`
- `banking/stockMarket/models.py`
- ggf. Migration nur falls Modellfeld/Constraint nötig ist (nicht erwartet; Logik basiert auf bestehenden Feldern).

**Schritte:**
1. `CustodyAccount` additive Methoden ergänzen (diagrammnah): `getQuantity(isin)`, `canSell(isin, quantity)`, optional `getHoldings()`/Query-Helfer.
2. `Stock.increaseQuantity(quantity)` ergänzen (symmetrisch zu `decreaseQuantity`, Validierung > 0, ganze Zahl).
3. `PurchasedStock.reduceQuantity()` bleibt Quelle der Wahrheit für Lot-Invariante.
4. Keine Änderung an `purchaseQuantity`/bestehenden BUY-Daten.

**Akzeptanzkriterien:**
- Methoden validieren Eingaben und verhindern negative/übermäßige Mengen.
- Bestehende BUY-Tests bleiben grün.

**Tests:** Unit-Tests für `getQuantity/canSell/increaseQuantity`.

### WP-S2 – TransactionManagementService.sell_stock (Kern)

**Betroffene Stellen:**
- `banking/transactionmanagement/services.py`
- optional dünner Wrapper `sellStock(...)` für Diagramm-Nähe (delegiert auf `sell_stock`).

**Schritte:**
1. Signatur analog BUY: `sell_stock(*, actor, customer, custody_account_id, isin, quantity, confirm, expected_price=None, request_id=None, gateway=None)`.
2. Vorab: Request-ID normalisieren, Cancel-Pfad auditieren (`STOCK_SALE`, `CANCELLED`), Eingaben validieren.
3. In `transaction.atomic()`:
   - CustodyAccount + `refCheckAcc` mit `select_for_update()` laden und Ownership/Deletion prüfen.
   - CheckingAccount mit `select_for_update()` laden und Ownership/Deletion prüfen.
   - Idempotenz: vorhandene `PaymentOperation` mit gleicher `requestId` prüfen; wenn passender SELL-Trade zur gleichen CustodyAccount existiert -> Erfolgsmeldung idempotent.
   - Stock mit `select_for_update()` laden.
   - FIFO-Lots laden: `PurchasedStock.objects.select_for_update().filter(custody_account=custody, stock=stock, remaining_quantity__gt=0).order_by('purchase_date', 'id')`.
   - Verfügbare Menge prüfen (`sum remaining_quantity >= quantity`).
   - Quote holen; Preis validieren; bei Preisänderung ablehnen; Stock-Preis/Timestamp aktualisieren wenn nötig.
   - `total = (quote.price * quantity).quantize(Decimal('0.01'))`.
   - Settlement-Konto gutschreiben: `checking.credit(total)` + save.
   - Stock-Inventar erhöhen: `stock.increaseQuantity(quantity)` + save.
   - `PaymentOperation` (`TRADE_SETTLEMENT`, `requestedAmount=total`, `targetIban/checking.iban`, `targetBic/customer.bank.bic`) erstellen.
   - `StockTrade` (`SELL`, Gesamtmenge, `executionPrice=quote.price`, `executedAt=now`, custody/stock/paymentOperation, `customerNumber/isin/tradeDate` Snapshots) erstellen.
   - FIFO-Reduktion: über Lots iterieren, pro Lot `reduceQuantity(min(rest, lot.remaining_quantity))`, `save(update_fields=['remaining_quantity'])`.
   - `Transaction`-Posting erstellen (Credit auf Settlement-Konto; `description`/`remittancePurpose` klar „Stock sale“).
   - Statement holen/erstellen (`_get_or_create_statement`) und `creditCount/totalCredit/closingBalance` aktualisieren.
   - Success-Audit mit Details (`trade_id`, `custody_account_id`, `isin`, `quantity`, `price`, `total`, betroffene Lot-IDs optional).
4. Fehlerpfad: `ValidationError`, `MarketDataError`, DoesNotExist, `IntegrityError` wie BUY behandeln; Failure-Audit außerhalb Rollback.

**Akzeptanzkriterien:**
- Kein negativer Bestand, keine Überentnahme, keine Cash-Bewegung auf CustodyAccount.
- FIFO korrekt über mehrere Lots.
- Preisänderung bricht sicher ab.
- Wiederholte gleiche Request-ID bucht nicht doppelt.
- Failure hinterlässt keine Finanz-/Lot-/Inventaränderung.

**Tests:**
- Erfolgreicher Verkauf (ein Lot).
- Erfolgreicher Verkauf über mehrere FIFO-Lots.
- Teilverkauf lässt `purchaseQuantity` unverändert.
- Unzureichende gehaltene Menge -> Fehler, keine Mutation.
- Preis geändert -> Fehler.
- Idempotente Wiederholung.
- Falscher Kunde/fremdes CustodyAccount -> Fehler.
- MarketDataError -> Fehler + Audit.
- Gelöschtes Konto/Kunde -> Fehler.

### WP-S3 – UI / Views / URLs

**Betroffene Stellen:**
- `banking/stockMarket/views.py`
- `banking/stockMarket/urls.py`
- `banking/stockMarket/templates/stockMarket/sell.html` (neu)
- optional Navigation in bestehenden Templates
- `banking/stockMarket/tests.py`

**Schritte:**
1. Route `path("sell/", views.sell_stock, name="sell-stocks")`.
2. View analog `purchase_stock`: `_customer_for_user`, Basis-Kontext mit CustodyAccounts und Holdings.
3. Holdings-Kontext: pro CustodyAccount/ISIN aggregierte verfügbare Menge + Lots (für Anzeige). Nur `remaining_quantity > 0`.
4. Preview: Quote holen, Total berechnen, prüfen dass genug gehaltene Menge vorhanden, Preis/Total/Settlement-Konto anzeigen.
5. Confirm: `TransactionManagementService.sell_stock(...)` aufrufen.
6. Erfolgsmeldung + aktualisierte Holdings sichtbar (mindestens Redirect auf Sell-Seite mit aktualisiertem Bestand; idealerweise gleiche Bestätigungs-/Holdings-Verbesserung wie WP1 im BUY-Plan).

**Akzeptanzkriterien:**
- Nur eigene Holdings sichtbar.
- Preview mutiert keine Daten.
- Confirm zeigt Erfolg und aktualisierte Restmengen.
- Cancel bucht nichts.

**Tests:**
- GET zeigt Holdings.
- Preview zeigt Total/Preis.
- Confirm verkauft und aktualisiert Checking/Stock/Lots.
- Fremder Zugriff/gelöschter Kunde wird geblockt.

### WP-S4 – Statement/Audit-Konsistenz

**Betroffene Stellen:**
- `banking/transactionmanagement/services.py`
- ggf. `statementsTransactionHistory/services.py` (wenn WP2 aus BUY-Plan schon umgesetzt ist)

**Schritte:**
1. SELL nutzt denselben Statement-Mechanismus wie BUY (`_get_or_create_statement` oder später `StatementService`).
2. Credit-Posting muss Statement-Totale korrekt erhöhen (`creditCount`, `totalCredit`, `closingBalance`).
3. Audit-Eventtypen konsistent: `STOCK_SALE` mit `CANCELLED`/`SUCCESS`/`FAILED`.
4. Keine sensiblen Daten in Auditdetails.

**Tests:** Statement-Totale nach SELL korrekt; Audit bei Failure vorhanden.

### WP-S5 – Doku-/Entscheidungsnachzug

**Betroffene Stellen:**
- `PROJECT_DECISIONS.md` (bei Umsetzung ergänzen)
- `PROJECT_OVERVIEW.md` (Status SELL)
- `PROPOSED_MODEL_CHANGES.md` (nur falls Schema/Methodenänderung dokumentiert werden soll)
- externer Doku-Ordner: Klassendiagramm/Sequence/UserStory ggf. um SELL ergänzen

**Schritte:**
1. User-confirmed planning decisions als formale Projektentscheidung eintragen.
2. Falls ein SELL-Sequence-Diagramm gewünscht: analog BUY, aber mit `credit(total)`, `increaseQuantity`, FIFO-Lot-Reduktion.
3. User Story für „Sell Stocks“ mit Akzeptanzkriterien ergänzen.

## 5. Daten-/Buchungsdesign (konkret)

**Erfolgspfad (eine atomare DB-Transaktion):**
1. Lock CustodyAccount, CheckingAccount, Stock, relevante PurchasedStock-Lots.
2. Revalidate Ownership, Request-ID, Menge, FIFO-Verfügbarkeit, Quote/Preis.
3. `checking.credit(total)`; `stock.increaseQuantity(quantity)`.
4. Create `PaymentOperation(kind=TRADE_SETTLEMENT, requestedAmount=total, targetIban=checking.iban, targetBic=customer.bank.bic, executedAt=now, requestId=request_id)`.
5. Create `StockTrade(type=SELL, quantity=total_qty, executionPrice=quote.price, executedAt=now, custodyAccount, stock, paymentOperation, customerNumber, isin, tradeDate)`.
6. Reduce FIFO lots (`remaining_quantity -= take`), save changed lots.
7. Create `Transaction` (positive amount, source/target so dass Posting als Credit auf Settlement-Konto erkannt wird; `paymentOperation` gesetzt; `statement` gesetzt).
8. Update Statement: `creditCount += 1`, `totalCredit += total`, `closingBalance = checking.balance`.
9. Write success audit.

**Hinweis zur Posting-Richtung:** Die bestehende `Transaction.isCredit()`-Logik prüft, ob das Statement-Konto der Zielseite entspricht. Für SELL muss das Settlement-Konto daher als Zielseite des Postings modelliert werden (analog zur bestehenden Semantik im Projekt prüfen, bevor implementiert wird).

## 6. Edge Cases / Tests (Mindestset)

- Verkauf genau der verfügbaren Restmenge (Lot wird 0, `purchaseQuantity` bleibt).
- Verkauf über 3 Lots: erstes voll, zweites voll, drittes teilweise.
- Zwei parallele Verkaufsversuche auf denselben Bestand (Locking/DB-Transaktion verhindert Überverkauf).
- Preisänderung zwischen Preview und Confirm.
- Request-ID erneut gesendet (idempotent, kein Doppel-Credit).
- ISIN existiert, aber gehört anderem Kunden / anderer CustodyAccount.
- CustodyAccount gelöscht / CheckingAccount gelöscht / Kunde gelöscht.
- Menge 0, negativ, Dezimalzahl, größer als Holding.
- MarketDataError / ungültiger Quote-Preis.
- Statement fehlt -> wird erstellt; offenes Statement mit falschem Zeitraum -> Fehler wie bisher.

## 7. Risiken / Guardrails

- **Kein Überverkauf:** nur unter Row-Locks und nach Summenprüfung der FIFO-Lots.
- **Keine Custody-Cash-Buchung:** Geld nur auf Referenz-Girokonto.
- **Keine Stillen Datenänderungen:** `purchaseQuantity` bleibt historisch.
- **Atomik:** Geld, Inventar, Lot-Reduktion, Trade, Posting, Statement in einer Transaktion.
- **Idempotenz:** gleiche Request-ID darf nicht doppelt gutschreiben.
- **Audit:** Failure-Audit außerhalb Rollback; keine Secrets.
- **Scope:** keine Fees/Taxes/Fractional Shares/echte Markt-API.

## 8. Reihenfolge

1. WP-S5 Vorab: Entscheidungen in `PROJECT_DECISIONS.md`-Entwurf festhalten (bei Umsetzung).
2. WP-S1 Modell-Helfer + Unit-Tests.
3. WP-S2 Service + Service-Tests (Kern).
4. WP-S3 UI + HTTP-Tests.
5. WP-S4 Konsistenzcheck Statement/Audit.
6. Doku-Update.

## 9. Definition of Done

- [x] `sell_stock` im `TransactionManagementService` umgesetzt und getestet.
- [x] FIFO-Lot-Reduktion über mehrere Lots korrekt.
- [x] `Stock.quantity` steigt beim Verkauf; Checking wird gutgeschrieben.
- [x] `StockTrade(SELL)`, `PaymentOperation`, `Transaction`, Statement, Audit werden atomar/konsistent erzeugt.
- [x] Idempotenz und Preisänderungs-Schutz funktionieren.
- [x] Sell-UI zeigt Holdings, Preview, Confirm, Fehler/Erfolg.
- [x] `python manage.py test stockMarket account transactionmanagement` (mindestens betroffene Apps) grün.
- [x] `python manage.py makemigrations --check` grün.
- [x] `PROJECT_DECISIONS.md`/`PROJECT_OVERVIEW.md` bei Umsetzung aktualisiert.