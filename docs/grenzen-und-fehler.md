# Grenzen und Fehlerbilder

## Abfrage, Takt und Seiten

| Was | Wert |
|---|---|
| Takt je Entity | `interval_seconds`, Standard 60 (Einstellung „Poll interval“, 15 bis 3600 s), ±10 % Zufallsanteil |
| Anfragen gleichzeitig je Zugang | 4 |
| Entities je Zugang, die abgefragt werden | 100 (laut Vertrag dürfte der Host bis zu 2000 nennen) |
| Aufgaben je Anfrage | 50 (Seitengröße; Vikunja begrenzt sie meist selbst auf 50) |
| Seiten je Entity und Takt | 10, also höchstens 500 offene Aufgaben (bei einer Ansicht: je Spalte) |
| Antwort von Vikunja | höchstens 2 MiB, sonst „nicht wie Vikunja“ |
| Anfrage-Zeitlimit | 10 s je Anfrage, 9 s je Abfrage (`todo`, `states`) insgesamt |
| Aktive Zugänge je Instanz | 20 (Einstellung „Active accounts per instance“, 1 bis 200) |
| Nachlauf nach dem letzten Bedarf | 60 s (Einstellung „Keep an account active…“, 5 bis 3600 s) |
| Wiederholung nach einem Ausfall | 1 s, verdoppelt bis 60 s, mit Zufallsanteil |
| Pause nach abgelehntem Token | 60 s, oder sofort nach neuen Zugangsdaten |
| Zustandsnachrichten | höchstens alle 100 ms |

**Wenn die Seitengrenze greift:** Ist die letzte der 10 Seiten noch voll, gibt es vermutlich mehr Aufgaben. Der
Konnektor setzt dann am Zustand das Attribut `truncated: true`; die Anzahl ist eine Untergrenze (höchstens 500). Bei
der Abfrage `todo` kommen ohnehin höchstens 200 Einträge. Der Vertrag kennt kein eigenes Signal dafür, deshalb ist
es ein Attribut.

**Zugang „verbunden“** heißt hier: Die letzte Anfrage mit dem Token hat funktioniert. Es gibt keine dauerhafte
Verbindung. Auf die Obergrenze zählen Zugänge, die gerade abfragen oder im Nachlauf sind.

## Der Status eines Zugangs

Der Konnektor meldet je Zugang eine Phase und, bei Fehlern, einen kurzen Text. Der Text geht bis in den Browser und
enthält deshalb nie eine Adresse, ein Token oder eine Meldung von Vikunja.

| Phase | Text | Bedeutung | Was tun |
|---|---|---|---|
| `idle` | – | keine Abfrage (kein Bedarf, Nachlauf vorbei, oder neue Zugangsdaten) | nichts |
| `connecting` | – | die erste Anfrage läuft | – |
| `connected` | – | die letzte Anfrage hat funktioniert | – |
| `auth_failed` | „Token abgelehnt“ | Vikunja hat das Token abgelehnt (`401` oder `403`) | neues Token erstellen und beim Zugang eintragen; Rechte und Ablaufdatum des Tokens prüfen |
| `auth_failed` | „Kein Token hinterlegt“ | beim Zugang ist kein Token gespeichert | Token eintragen |
| `error` | „Vikunja nicht erreichbar“ | Netzfehler, Zeitüberschreitung oder `5xx` | Adresse, Netz, Firewall, Zertifikat prüfen (**vom Core aus**); der Konnektor versucht es mit Backoff weiter |
| `error` | „Vikunja bremst Anfragen“ | Vikunja antwortet `429` | längeren Takt einstellen; der Konnektor versucht es mit Backoff weiter |
| `error` | „Adresse antwortet nicht wie Vikunja“ | die Adresse antwortet, aber nicht mit Vikunja-JSON (Weiterleitung, HTML-Seite, zu große Antwort) | Adresse prüfen (Port, Pfad, Proxy, kein `/api/v1`-Zusatz nötig) |
| `error` | „Zugangsdaten nicht lesbar“ | das Token ist gespeichert, aber der Secret-Store (Vault) antwortet nicht | Vault prüfen; wird erneut versucht |
| `error` | „Zu viele Verbindungen“ | die Obergrenze je Instanz ist erreicht | Obergrenze erhöhen oder weniger Zugänge gleichzeitig nutzen |

Ein abgelehntes Token versucht der Konnektor **nicht** von sich aus erneut: Wiederholte Fehlanmeldungen füllen das
Log von Vikunja und lösen dort unter Umständen eine Sperre aus. Frühestens nach 60 s und nur, wenn wieder Bedarf
entsteht (neuer `dash:want`, Abfrage), folgt ein neuer Versuch. Läuft eine Anfrage gleichzeitig mit anderen in
dieselbe Ablehnung, wird sie einmal gemeldet.

### Typische Ursachen bei `auth_failed`

- Das Token ist abgelaufen oder wurde in Vikunja gelöscht.
- Dem Token fehlt ein Lesezugriff (Projekte, Aufgaben, Ansichten). Vikunja antwortet dann `401` oder `403`.
- Das Token gehört zu einem anderen Vikunja als die Adresse.

## Fehlercodes bei Abfragen und Aufrufen

| `code` | Bedeutung |
|---|---|
| `unknown_account` | der Zugang existiert nicht |
| `bad_entity`, `bad_parameter`, `bad_query` | Anfrage ungültig; der Konnektor hat **vor** jeder Anfrage an Vikunja abgelehnt (`bad_query`: andere Art als `todo`, `states`) |
| `action_not_declared` | jeder `dash:call`: Der Konnektor hat keine Aktionen |
| `not_connected` | Vikunja ließ sich nicht erreichen oder antwortete unbrauchbar (Token abgelehnt, nicht erreichbar, Obergrenze, fremde Antwort) |
| `not_found` | Projekt oder Ansicht gibt es nicht (oder der Benutzer darf sie nicht sehen) |
| `timeout` | Vikunja antwortete nicht in 9 s |
| `internal_error` | unerwarteter Fehler im Konnektor; steht im Log (ohne Zugangsdaten) |

## Was der Konnektor bewusst nicht tut

- **Nichts schreiben.** Es gibt keine Aktion, und der Code kann nur `GET` senden.
- **Kein** freier REST-Pfad: Jede Anfrage ist eine von vier festen Formen (Projektliste, Projekt, Aufgaben eines
  Projekts, Aufgaben einer Ansicht), zusammengesetzt aus ganzen Zahlen.
- **Keine** Weiterleitungen (HTTP 3xx) und kein Proxy aus der Umgebung.
- **Keine** persönlichen Zugänge.
- **Kein** Zustand ohne Bedarf: Für einen Zugang ohne `dash:want` kommt nichts auf den Bus, und es gibt keine
  Anfrage an Vikunja.
- **Keine** erledigten Aufgaben, Beschreibungen, Labels, Bearbeiter.
- Wünsche für einen Zugang, den es (noch) nicht gibt, werden verworfen; der Host schickt den aktuellen Bedarf nach
  jeder neuen `dash:accounts`-Liste erneut.
