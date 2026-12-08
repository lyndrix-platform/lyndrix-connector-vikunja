# Changelog

Alle nennenswerten Änderungen an diesem Plugin. Das Format folgt
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/); die Version entspricht der `version` im Manifest.

## [Unreleased]

## [0.1.0] - 2026-12-07

Erste veröffentlichte Version. Braucht Extended Dashboards ab 0.2.0 und Lyndrix-Core ab 1.13.0.

### Hinzugefügt
- Konnektor `vikunja` für Extended Dashboards: `hello` mit Domain `todo`, Fähigkeiten `state` und `todo`, ohne
  Aktionen und mit `account_schema`; `accounts`, `status`, `state`, `call_result`, `query_result`, `bye` nach dem
  Bus-Vertrag des Hosts.
- Entities `todo.project_<id>` (offene Aufgaben eines Projekts, Zustand = Anzahl) und
  `todo.project_<id>_view_<ansicht>` (Kanban-Ansicht, zusätzlich das Attribut `buckets` mit Titel und Anzahl je
  Spalte in Reihenfolge des Boards).
- Abfragen `todo` (Einträge im Format des Home-Assistant-Konnektors, bei einer Ansicht mit `bucket`) und `states`.
- Abfrage in festem Takt, nur solange eine Entity gewünscht ist (Standard 60 s, 15 bis 3600 s, ±10 % Zufallsanteil),
  höchstens vier Anfragen gleichzeitig je Zugang, begrenzte Seitenzahl (`truncated`, wenn die Grenze greift),
  Nachlauf (Standard 60 s), Backoff bei Ausfällen, kein Wiederholungssturm bei abgelehntem Token (`auth_failed`,
  frühestens nach 60 s oder mit neuen Zugangsdaten).
- Gemeinsame Zugänge: `GET /accounts`, `PUT/DELETE /accounts/{id}`, `POST /accounts/test` (eine authentifizierte
  Leseanfrage, grobe Antwort `auth_failed`, `unreachable` oder `not_vikunja`); Recht `accounts.manage`; Token im
  Secret-Store; `dash:accounts` lokal und `dash:accounts_changed` an die anderen Instanzen.
  `/accounts/me` antwortet `404 personal_accounts_not_supported`.
- Sprachdateien `en` und `de` für das Zugangsformular.

### Behoben (vor der Veröffentlichung)
- Eine Gegenstelle, die kein HTTP spricht (SSH-Banner, kaputte Statuszeile, abgebrochene Header oder Antwort,
  nicht UTF-8), brachte eine Ausnahme aus dem HTTP-Helfer: `POST /accounts/test` antwortete 500, eine Abfrage
  `internal_error` und die Phase blieb auf `connecting`. Der Helfer ist jetzt total (`not_vikunja` bzw.
  `unreachable`); eine unerwartete Ausnahme beim Lesen einer fremden Antwort gilt als unbrauchbare Antwort
  (`not_connected`, Phase `error`, kein Traceback).
- Ein offenes Dashboard erholte sich nach einem abgelehnten Token nie. Jetzt folgt, solange der Bedarf besteht, nach
  jeder Pause von 60 s genau eine Anfrage je Zugang; bei Erfolg läuft die Abfrage mit einem `full`-Zustand weiter.
- Wechselte der Zugang durch eine Abfrage zurück zu `connected`, blieb der offene Strom tot. Jede Rückkehr aus
  `auth_failed` oder `error` liest nun alle gewünschten Entities neu und sendet `full` (auch nach Netzfehlern,
  `5xx` und Zeitüberschreitungen).
- Anfragen einer Runde, die hinter einer Ablehnung warteten, gehen nicht mehr heraus. Dazu liest der Konnektor bei
  einem nicht bewiesenen Zugang (nicht `connected`) zuerst genau eine Entity und erst nach deren Erfolg die übrigen
  parallel; bei Ablehnung oder Ausfall bleibt es bei einer Anfrage. Der `full`-Zustand wartet weiter auf die ganze Menge.
  Die zuerst gelesene Entity wechselt nach jedem Fehlversuch, damit eine einzelne dauerhaft fehlerhafte Entity die
  übrigen nicht aufhält.
- Die Tests waren zeitabhängig (kurze Pausen mit echtem Schlafen, Zeitstempel von Hand verschoben). `Tuning` nimmt
  jetzt Uhr, Wanduhr und Wartefunktion entgegen; die Tests schieben eine Testuhr gezielt weiter.

### Sicherheit
- Es verlässt nur `GET` den Konnektor, keine Weiterleitung wird verfolgt, kein Proxy aus der Umgebung, Antworten
  sind auf 2 MiB begrenzt, Pfade werden aus ganzen Zahlen gebaut.
