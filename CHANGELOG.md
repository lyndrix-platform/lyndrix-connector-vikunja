# Changelog

Alle nennenswerten Änderungen an diesem Plugin. Das Format folgt
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/); die Version entspricht der `version` im Manifest.

## [0.1.0]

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

### Sicherheit
- Es verlässt nur `GET` den Konnektor, keine Weiterleitung wird verfolgt, kein Proxy aus der Umgebung, Antworten
  sind auf 2 MiB begrenzt, Pfade werden aus ganzen Zahlen gebaut.
