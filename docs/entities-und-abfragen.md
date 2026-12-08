# Entities und Abfragen

## Domains und Entities

Der Konnektor liefert genau eine Domain: `todo`. Es gibt zwei Arten von Entities, beide nur aus Zahlen:

| Entity | Bedeutung | Zustand `s` | Attribute |
|---|---|---|---|
| `todo.project_<id>` | die **offenen** Aufgaben eines Projekts | Anzahl als Text, z. B. `"3"` | `friendly_name` (Titel des Projekts) |
| `todo.project_<id>_view_<ansicht>` | eine Kanban-Ansicht des Projekts | Anzahl der offenen Aufgaben als Text | `friendly_name` (Projekt / Ansicht), `buckets` |

`buckets` ist eine Liste `{"title": "Todo", "count": 2}` in der Reihenfolge des Boards, höchstens 50 Spalten, Titel
höchstens 80 Zeichen. Eine Ansicht, die kein Board ist (Liste, Tabelle, Gantt), liefert eine leere `buckets`-Liste
und die Aufgaben so, wie Vikunja sie nennt. `truncated: true` steht nur, wenn die Seitengrenze gegriffen hat
(siehe [Grenzen](grenzen-und-fehler.md#abfrage-takt-und-seiten)); Zahlen sind dann eine Untergrenze.

Die ID muss genau so geschrieben sein: `^todo\.project_[0-9]{1,9}(_view_[0-9]{1,9})?$`, beide Zahlen ab 1 und ohne
führende Nullen. Alles andere (`todo.project_01`, `todo.einkauf`, Pfadteile) ist für diesen Konnektor keine Entity
und wird nicht abgefragt. Hinter `todo.project_…` stehen nie Texte: Der Konnektor macht aus der ID ganze Zahlen,
und nur aus diesen Zahlen entstehen die Anfragen an Vikunja.

### Projekt- und Ansichts-ID finden

Öffne das Projekt in Vikunja und sieh in die Adresszeile:

- `https://vikunja.example/projects/3/…` → die Projekt-ID ist `3`.
- Bei Vikunja ab 0.24 hat jede Ansicht eine eigene Adresse: `https://vikunja.example/projects/3/12` → die
  Ansicht hat die ID `12`. Öffne dazu im Projekt den Reiter der Kanban-Ansicht.

Die Entities heißen dann `todo.project_3` und `todo.project_3_view_12`; im Dashboard `vikunja/todo.project_3`.
Zugang und Token müssen das Projekt sehen dürfen, sonst ist die Entity „nicht vorhanden“ (siehe unten).

### Was „nicht vorhanden“ heißt

Gibt es ein Projekt oder eine Ansicht nicht (oder darf der Benutzer sie nicht sehen, Vikunja antwortet `404`),
fehlt die Entity im ersten `full`-Zustand, und eine bis dahin vorhandene Entity wird mit `null` entfernt. Taucht sie
wieder auf, kommt sie als Änderung zurück.

## Zustände: Abfrage nach Bedarf

Solange ein Dashboard eine Entity braucht (`dash:want`), liest der Konnektor sie alle `interval_seconds`
(Einstellung, Standard 60, 15 bis 3600) mit ±10 % Zufallsanteil, je Entity eine Anfrage pro Takt (der Projekttitel
wird einmal gelesen und rund zehn Minuten wiederverwendet). Ohne Bedarf gibt es **keine** Anfrage. Die Nachrichten:

- Nach dem Start des Bedarfs ein `full`-Zustand mit allen Entities, die es gibt.
- Danach nur Änderungen, höchstens alle 100 ms gebündelt. `lc` ändert sich nur, wenn sich Zustand oder Attribute
  ändern; es ist der Zeitpunkt, zu dem **dieser Konnektor** die Änderung bemerkt hat (Vikunja liefert keinen).
- Wird der Bedarf leer, hört die Abfrage sofort auf; der Zugang bleibt noch den Nachlauf (Standard 60 s)
  `connected`, dann meldet er `idle`. Kommt der Bedarf im Nachlauf zurück, geht es mit den gemerkten Werten weiter.
- Höchstens 100 Entities je Zugang werden abgefragt (die ersten nach Sortierung der IDs); mehr als 4 Anfragen
  gleichzeitig je Zugang gibt es nie.

## Abfrage `todo`

`{entity_id}`, nur `todo.project_…`. Antwort: eine Liste von Einträgen, im selben Format wie der
Home-Assistant-Konnektor, damit eine `tasks`-Karte mit beiden Konnektoren läuft:

```json
[
  {"summary": "Beispielaufgabe", "uid": "101", "status": "needs_action", "due": "2030-01-02T10:00:00Z", "priority": 3},
  {"summary": "Noch eine", "uid": "102", "status": "needs_action", "bucket": "Doing"}
]
```

| Feld | Inhalt |
|---|---|
| `summary` | Titel der Aufgabe, höchstens 200 Zeichen, als reiner Text |
| `uid` | die Aufgaben-ID von Vikunja als Text |
| `status` | immer `needs_action`: Es gibt nur offene Aufgaben (erledigte liefert der Konnektor nicht) |
| `due` | Fälligkeit als UTC-Zeit, nur wenn gesetzt |
| `priority` | 1 bis 5, nur wenn gesetzt (Vikunja: 0 = keine) |
| `bucket` | Titel der Spalte, **nur bei einer Ansicht** (zusätzliches Feld; der Host prüft bei `todo` nur, dass es eine Liste von Objekten ist) |

Beschreibungen, Labels, Bearbeiter und Kommentare werden nicht gelesen. Höchstens 200 Einträge; die Reihenfolge ist
die von Vikunja (bei einer Ansicht: Spalte für Spalte in Board-Reihenfolge). Die Abfrage verbindet bei Bedarf, ein
`dash:want` ist nicht nötig.

## Abfrage `states`

`{entity_ids: [...]}` (1 bis 50, ohne Doppelte), nur für den Host. Antwort `{"states": {"<id>": {"s": "3"}}}` für
die IDs, die Entities dieses Konnektors sind und existieren; alle anderen fehlen (der Host liest das als
„unbekannt“). Keine Attribute, kein `lc`.

## Aktionen

Es gibt keine. `hello` erklärt `actions: {}` und nicht die Fähigkeit `actions`; jedes `dash:call` antwortet
`action_not_declared` (bei unbekanntem Zugang `unknown_account`), ohne dass der Konnektor etwas anfragt.
