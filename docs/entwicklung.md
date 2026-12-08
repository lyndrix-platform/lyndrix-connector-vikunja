# Entwicklung

## Aufbau

```
entrypoint.py              Manifest und Verdrahtung (kein Fachcode)
app/model/                 Grenzen, Entity-IDs, Aufgaben und Zustände, Adressprüfung, Tabelle
app/logic/vikunja_client.py  die eine GET-Stelle: keine Weiterleitung, Größenlimit, Pfade aus Zahlen
app/logic/fetch.py         Projekt oder Kanban-Ansicht lesen, begrenzte Seiten
app/logic/link.py          ein Zugang: Abfrage nach Bedarf, Nachlauf, Backoff, Zustand
app/logic/queries.py       todo und states
app/logic/connector.py     der Bus
app/logic/accounts.py      Zugänge, Secret-Store, Test
app/api/router.py          die /accounts-Routen
locales/                   connector_vikunja.en.json, connector_vikunja.de.json (Formularbeschriftungen)
tests/                     Tests mit nachgebautem Vikunja (tests/support/fake_vikunja.py)
```

## Tests

```bash
pip install -r requirements-dev.txt
EDASH_HOST_PATH=/pfad/zu/lyndrix-plugin-extended-dashboards pytest
ruff check . && black --check .
```

Die Tests brauchen kein Netz außer `127.0.0.1`: Vikunja ist eine Gegenstelle im Testprozess (HTTP auf einem
zufälligen Port; sie zeichnet jede Anfrage mit Methode, Pfad und Query auf, damit die Tests „nur `GET`“, „keine
Anfrage ohne Bedarf“ und „keine Anfrage während der Pause“ nachzählen können).

### Die Prüf-Suite des Hosts

Jeder Konnektor muss die Prüf-Suite des Hosts bestehen (`app/testing/connector_conformance.py` im Repository von
Extended Dashboards). Dieses Repository lädt sie aus einem Checkout:

- Setze `EDASH_HOST_PATH` auf das Verzeichnis des Host-Checkouts (dort liegt `app/testing/`).
- Ohne die Variable überspringen `tests/test_conformance.py`, `tests/test_host_contract.py` und ein Test in
  `tests/test_queries.py` sich mit einem Hinweis. Alle anderen Tests laufen trotzdem.
- Der Host heißt als Paket auch `app`; `tests/support/host_suite.py` lädt ihn deshalb unter dem Namen
  `edash_host_app` und schreibt keine `.pyc`-Dateien in den Checkout.

Von den 21 Prüfungen der Suite laufen 14, 7 werden übersprungen, weil der Konnektor bewusst keine Aktionen, keine
`history`/`registries`-Abfrage und keine persönlichen Zugänge hat: „call without want connects on demand“, „query
without want succeeds“ (die Suite nutzt dafür `history`/`registries`; die Verbindung bei Bedarf prüft hier
`states without want succeeds`), „call: bad parameters refused“, die drei „foreign personal account“-Prüfungen und
„call at the connection cap answers not_connected“. Die Obergrenze prüft `tests/test_connection.py` selbst.

Läuft die Suite mit einem Core-Checkout im Pfad (`PYTHONPATH=<core>/app`, dazu `STORAGE_DIR`, `SECURITY_DIR` und
`GIT_STORAGE_DIR` auf ein beschreibbares Verzeichnis), nutzen die Tests das echte `core.api` statt des Platzhalters
in `tests/core_stub.py`.

## Was nicht geprüft ist

Die Tests laufen gegen die Gegenstelle; zusätzlich lief der Konnektor in einem echten Core 1.13 (eine und zwei
Instanzen), ebenfalls gegen die Gegenstelle. **Nicht** geprüft ist ein echtes Vikunja. Woher die Formen bekannt sind:

| Was | Herkunft |
|---|---|
| `GET /api/v1/projects/{projekt}/views/{ansicht}/tasks` einer Kanban-Ansicht antwortet mit einer Liste von Spalten (`id`, `title`, `tasks`); Aufgaben mit `title`, `done`, `updated` | **bekannt**: der alte „Pipeline“-Lesezugriff des Wand-Dashboards (`app/logic/card_data.py` im Host), läuft dort im Betrieb |
| Authentifizierung mit `Authorization: Bearer <Token>` | **bekannt**: derselbe alte Zugriff (`app/logic/http.py`) |
| `page` und `per_page` auf der Ansicht gelten **je Spalte**; Spaltenfeld `count` | **angenommen** (Vikunja-Verhalten bei Bucket-Ansichten); der Konnektor nutzt `count` nicht, sondern zählt die gelesenen offenen Aufgaben |
| `GET /api/v1/projects/{id}/tasks` mit `page`, `per_page` und `filter=done = false` | **angenommen** (Vikunja-API ab 0.24); ist der Filter unbekannt, filtert der Konnektor erledigte Aufgaben selbst heraus, die Seitenobergrenze greift dann früher |
| `GET /api/v1/projects/{id}` mit `title` und `views` (je `id`, `title`) | **angenommen** |
| `GET /api/v1/projects` als Liste, `page`, `per_page` | **angenommen** (Test-Anfrage) |
| Seitengröße höchstens 50 | **angenommen** (Vikunja-Standard `maxitemsperpage`); ist sie kleiner, wird der Konnektor die Seite als „nicht voll“ lesen und zu früh aufhören |
| `due_date` mit Nullwert `0001-01-01T00:00:00Z` für „keine“; `priority` 0 bis 5 | **angenommen** |
| `401`/`403` bei einem ungültigen Token; `404` bei unbekanntem Projekt oder Ansicht | **angenommen** |
| Die Ansichts-ID steht in der Adresse (`/projects/3/12`); Ort und Namen des Token-Menüs („API-Tokens“) in den Einstellungen | **angenommen** (Vikunja ab 0.24); die Einrichtung beschreibt es entsprechend vorsichtig |
| Welche Token-Berechtigungen für diese vier Lesezugriffe nötig sind | **nicht geprüft**; die Einrichtung nennt nur „lesend“ |
| `ModuleContext`: `aget_secret`, `aset_secret` (Löschen = leerer Text), `aget_all_settings`, `emit(cluster=True)` | in einem laufenden Core 1.13 bestätigt (Zugang überlebt einen Neustart, Änderung erreicht die zweite Instanz) |

Vor dem ersten Einsatz also: einen Zugang mit **Testen** prüfen, dann ein Dashboard mit einer Projekt-Entity und
einer Kanban-Ansicht, die Anzahl und die Spalten mit Vikunja vergleichen und prüfen, ob sich die Zahl nach dem
Erledigen einer Aufgabe binnen eines Taktes ändert.
