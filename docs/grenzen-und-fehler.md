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
| `connecting` | – | die erste Anfrage nach `idle` läuft (eine Wiederholung nach Fehler behält ihre Phase, bis sie klappt) | – |
| `connected` | – | die letzte Anfrage hat funktioniert | – |
| `auth_failed` | „Token abgelehnt“ | Vikunja hat das Token abgelehnt (`401` oder `403`) | neues Token erstellen und beim Zugang eintragen; Rechte und Ablaufdatum des Tokens prüfen |
| `auth_failed` | „Kein Token hinterlegt“ | beim Zugang ist kein Token gespeichert | Token eintragen |
| `error` | „Vikunja nicht erreichbar“ | Netzfehler, Zeitüberschreitung oder `5xx` | Adresse, Netz, Firewall, Zertifikat prüfen (**vom Core aus**); der Konnektor versucht es mit Backoff weiter |
| `error` | „Vikunja bremst Anfragen“ | Vikunja antwortet `429` | längeren Takt einstellen; der Konnektor versucht es mit Backoff weiter |
| `error` | „Adresse antwortet nicht wie Vikunja“ | die Adresse antwortet, aber nicht mit Vikunja-JSON (Weiterleitung, HTML-Seite, zu große Antwort) | Adresse prüfen (Port, Pfad, Proxy, kein `/api/v1`-Zusatz nötig) |
| `error` | „Zugangsdaten nicht lesbar“ | das Token ist gespeichert, aber der Secret-Store (Vault) antwortet nicht | Vault prüfen; wird erneut versucht |
| `error` | „Zu viele Verbindungen“ | die Obergrenze je Instanz ist erreicht | Obergrenze erhöhen oder weniger Zugänge gleichzeitig nutzen |

Ein abgelehntes Token wird nicht im Takt wiederholt: Wiederholte Fehlanmeldungen füllen das Log von Vikunja und
lösen dort unter Umständen eine Sperre aus. Stattdessen gilt eine **Pause von 60 s**, in der keine Anfrage
herausgeht (auch keine Abfrage). Ist ein Dashboard offen (der Bedarf ist nicht leer), folgt danach **genau eine**
Anfrage je Pause und Zugang, nicht je Entity. Ein falsches Token kostet so eine Anfrage pro Minute. Klappt sie, setzt
die Abfrage fort und der Konnektor sendet wieder einen `full`-Zustand; wird sie erneut abgelehnt, beginnt die nächste
Pause. Ohne Bedarf gibt es keine Wiederholung. Neue Zugangsdaten wirken sofort. Gleichzeitige Anfragen derselben
Runde, die in dieselbe Ablehnung laufen, werden einmal gemeldet.

**Erst eine Anfrage, dann der Rest:** Solange ein Zugang nicht bewiesen ist (Phase nicht `connected`: erster Kontakt,
Wiederholung nach einem Ausfall oder einer Ablehnung), liest der Konnektor in einer Runde zuerst genau eine Entity.
Klappt sie, liest dieselbe Runde die übrigen parallel (höchstens 4 gleichzeitig); schlägt sie fehl, bleibt es bei dieser
einen Anfrage. Ein falsches Token oder ein toter Server kostet dadurch eine Anfrage je Versuch, nicht eine je Entity.
Der `full`-Zustand geht weiterhin erst hinaus, wenn die ganze gewünschte Menge gelesen wurde.

Welche Entity zuerst gelesen wird, wechselt nach jedem Fehlversuch. Antwortet eine einzelne Entity dauerhaft mit einem
Fehler (zum Beispiel ein Projekt, dessen Antwort zu groß ist), kommen die übrigen deshalb weiter an. Der Zugang wechselt
in diesem Fall aber zwischen `error` und `connected`, und die Werte der übrigen können sich um bis zu eine
Backoff-Stufe (höchstens 60 Sekunden) verspäten: Der Konnektor unterscheidet noch nicht zwischen einem Fehler des
Zugangs und dem einer einzelnen Entity.

**Rückkehr:** Jeder Wechsel zurück zu `connected` nach `auth_failed` oder `error` (gleich welche Anfrage ihn bemerkt:
die Abfrage im Takt oder eine Abfrage `todo`/`states`) liest alle gewünschten Entities sofort neu und sendet einen
`full`-Zustand. Bei Ausfällen (Netzfehler, `5xx`, `429`, Zeitüberschreitung) wiederholt der Konnektor mit Backoff, solange
der Bedarf besteht.

**Fremde Gegenstellen:** Antwortet unter der Adresse etwas, das kein HTTP spricht (zum Beispiel ein SSH-Dienst),
eine abgebrochene oder unlesbare Antwort kommt, ist das `not_vikunja` beim Test und „Adresse antwortet nicht wie
Vikunja“ im Status; Netzfehler und TLS-Fehler sind `unreachable`. Eine Abfrage antwortet dann `not_connected`, nie
`internal_error`, und die Phase bleibt nicht auf `connecting` stehen.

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
| `not_connected` | Vikunja ließ sich nicht erreichen oder antwortete unbrauchbar (Token abgelehnt, nicht erreichbar, Obergrenze, fremde oder kaputte Antwort); die Phase steht dann auf `error` bzw. `auth_failed` |
| `not_found` | Projekt oder Ansicht gibt es nicht (oder der Benutzer darf sie nicht sehen) |
| `timeout` | Vikunja antwortete nicht in 9 s |
| `internal_error` | unerwarteter Fehler im Konnektor selbst (nie die Folge einer Gegenstelle); steht im Log (ohne Zugangsdaten) |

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
