# Lyndrix Connector: Vikunja

Vikunja-Konnektor für [Extended Dashboards](https://github.com/lyndrix-platform/lyndrix-plugin-extended-dashboards).
Er liefert die offenen Aufgaben von Vikunja-Projekten und Kanban-Ansichten an die Dashboards. Er liest nur: Er
legt nichts an, ändert nichts und erledigt nichts. Er hat keine eigene Oberfläche: Das Formular für die Zugänge
baut der Host aus dem `account_schema`, gespeichert wird über die Routen dieses Plugins.

| | |
|---|---|
| Plugin-ID | `lyndrix.connector.vikunja` (Konnektor-Name `vikunja`, Entities in Dashboards: `vikunja/todo.project_3`) |
| Version | 0.1.0 (siehe [Stand und Grenzen](#stand-und-grenzen)) |
| API | `/api/plugins/lyndrix.connector.vikunja/accounts…` |
| Core | ab 1.13.0 (Plugin-API 1.15), Platzierung `any` |
| Abhängigkeit | Extended Dashboards `>=0.2.0` (der Core lädt das Plugin erst, wenn der Host aktiv ist) |

## Was er kann

- **Zustände** (`state`): Vikunja kennt keinen Push, der Konnektor fragt deshalb in einem festen Takt nach
  (Standard 60 s), und zwar nur, solange ein Dashboard die Entity gerade braucht.
- **Entities** der Domain `todo`: `todo.project_<id>` (offene Aufgaben eines Projekts) und
  `todo.project_<id>_view_<ansicht>` (eine Kanban-Ansicht mit den Spalten und ihren Anzahlen).
- **Abfragen**: `todo` (die Aufgaben selbst, im selben Format wie beim Home-Assistant-Konnektor, sodass eine
  `tasks`-Karte mit beiden läuft) und `states` (der Zustand jetzt, ohne Abonnement; nur für den Host).
- **Keine Aktionen.** Jeder `dash:call` wird abgelehnt, und es verlässt nie etwas anderes als ein `GET` den
  Konnektor.
- **Gemeinsame Zugänge** mit Adresse, API-Token und Gruppenzuordnung. Persönliche Zugänge gibt es nicht: Das Modell
  dafür ist auf der Plattform noch nicht freigegeben, `/accounts/me` antwortet deshalb mit
  `404 personal_accounts_not_supported`.

Die Details stehen in `docs/`:

- [Einrichtung](docs/einrichtung.md): Plugin installieren, API-Token in Vikunja, Zugang anlegen
- [Zugänge](docs/zugaenge.md): Routen, Rechte, Felder, Geheimnisse, Cluster
- [Entities und Abfragen](docs/entities-und-abfragen.md): Projekt- und Ansichts-IDs finden, Zustände, `todo`, `states`
- [Grenzen und Fehlerbilder](docs/grenzen-und-fehler.md)
- [Entwicklung](docs/entwicklung.md): Tests, die Prüf-Suite des Hosts, was ungeprüft ist

## Sicherheit in Kürze

- Das Token liegt im Secret-Store des Cores (Vault), nie in der Datenbank, nie auf dem Bus, nie in einer Antwort
  oder einem Log.
- Die Adresse trägst du als Administrator ein, und **der Server ruft sie auf** (mit dem Token). Wer
  `accounts.manage` hat, kann den Core damit zu jedem Ziel im Netz schicken, das er erreicht. Vergib das Recht
  entsprechend. Weiterleitungen folgt der Konnektor nie, ein Proxy aus der Umgebung wird nie benutzt.
- Nur `GET`: Es gibt genau eine Stelle im Code, die Anfragen sendet, und sie kann nichts anderes senden.
- Pfade entstehen aus Zahlen: Entity-IDs enthalten nur Ziffern und werden zu ganzen Zahlen, bevor irgendein Pfad
  gebaut wird.
- Aufgabentexte gehen als reiner Text weiter (die Oberfläche maskiert sie), Beschreibungen, Labels und
  Bearbeiter werden gar nicht erst gelesen.

## Stand und Grenzen

- **Geprüft:** die automatischen Tests gegen eine nachgebaute Vikunja-Gegenstelle und die Prüf-Suite des Hosts; in
  einem echten Lyndrix-Core 1.13 mit einer Instanz und mit zwei Instanzen hinter einem Verteiler (Zugänge, Rechte,
  Stream, Abfragen, Fehlerbilder, nur lesende Anfragen, Token in keinem Log und keiner Antwort) – ebenfalls gegen
  die nachgebaute Gegenstelle.
- **Nicht geprüft: ein echtes Vikunja.** Welche Endpunkte, Parameter und Felder auf Annahmen beruhen, steht in
  [Entwicklung](docs/entwicklung.md#was-nicht-geprüft-ist). Prüfe deshalb nach dem Einrichten mit **Testen** und
  einem Dashboard mit einer Projekt- und einer Ansichts-Entity, ob die Zahlen stimmen.
- **Noch nicht enthalten:** persönliche Zugänge; Aufgaben anlegen oder abhaken (der Konnektor liest nur).

## Lizenz

Apache-2.0, siehe `LICENSE`.
