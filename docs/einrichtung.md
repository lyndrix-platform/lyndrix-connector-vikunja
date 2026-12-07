# Einrichtung

## 1. Plugin installieren

Das Plugin braucht Extended Dashboards (`lyndrix.plugin.extended_dashboards`, ab 0.1.0) und Core 1.13.0 oder neuer.
Installiere es wie jedes Lyndrix-Plugin über die Plugin-Verwaltung (Repository
`https://github.com/lyndrix-platform/lyndrix-connector-vikunja`, Release-Tag `v0.1.0`) und aktiviere es. Nach der
Installation ist es **nicht** automatisch aktiv (`auto_enable_on_install=False`): Es braucht erst einen Zugang.

Ohne den Host lädt der Core das Plugin nicht (die Abhängigkeit ist im Manifest eingetragen). Läuft es, aber der Host
nicht, bleibt es still: Der Konnektor antwortet nur auf `dash:*`-Nachrichten und fragt von sich aus nie bei Vikunja
nach.

Das Recht `accounts.manage` (Anzeige: „Manage Vikunja accounts“) gibt die Rolle „Vikunja Connector Administrator“,
die der Gruppe `INT_ADMIN` automatisch zugeordnet wird. Ohne dieses Recht kann niemand Zugänge ändern.

## 2. Einen eigenen Benutzer in Vikunja anlegen

Lege in Vikunja einen eigenen Benutzer für diesen Konnektor an, zum Beispiel `lyndrix-dashboards`, und teile ihm
**nur die Projekte** zu, die auf Dashboards erscheinen dürfen (als Mitglied mit Leserecht). Der Konnektor sieht
dann genau diese und nichts sonst. Nimm keinen persönlichen Benutzer: Ein Token erbt alles, was sein Benutzer
sehen darf.

## 3. API-Token erstellen

1. Melde dich in Vikunja als der neue Benutzer an.
2. Öffne die **Einstellungen** (Benutzermenü oben rechts) und dort den Reiter **API-Tokens**.
3. Wähle **Neues Token erstellen**, vergib einen Namen (`lyndrix`) und ein Ablaufdatum, das du dir merken kannst.
4. Wähle bei den Berechtigungen **nur lesende** Einträge: für die Gruppe `projects` (Projekte) und die Gruppe
   `tasks` (Aufgaben) jeweils „Alle lesen“ und „Eines lesen“, dazu, wenn die Liste sie anbietet, die Lesezugriffe für
   Ansichten (Views). Alles andere bleibt aus.
5. Kopiere das Token. Vikunja zeigt es nur dieses eine Mal.

Welche Berechtigungsgruppen deine Vikunja-Version genau anbietet, hängt von der Version ab. Der Konnektor braucht
Lesezugriff auf: die Projektliste, ein einzelnes Projekt, die Aufgaben eines Projekts und die Aufgaben einer Ansicht.
Meldet **Testen** `auth_failed`, oder lehnt eine Abfrage später ab, fehlt meist eines dieser Rechte (siehe
[Grenzen und Fehlerbilder](grenzen-und-fehler.md)).

Das Token trägst du im nächsten Schritt ein. Lege es nirgends sonst ab.

## 4. Zugang anlegen

Öffne in Lyndrix die Zugangsseite von Extended Dashboards, wähle den Konnektor „Vikunja“ und lege einen gemeinsamen
Zugang an:

| Feld | Bedeutung |
|---|---|
| ID | Kleinbuchstaben, Ziffern, `_`, `-` (höchstens 40 Zeichen), nicht `me` und nicht `default` |
| Bezeichnung | Anzeigename |
| Vikunja-Adresse | Basisadresse, z. B. `https://vikunja.example`; nur `http`/`https`, keine Zugangsdaten, kein `?` und kein `#` darin. Ein angehängtes `/api/v1` wird abgeschnitten |
| API-Token | das Token aus Schritt 3 |
| TLS-Zertifikat prüfen | Standard an. Nur bei einem selbst signierten Zertifikat in einem vertrauenswürdigen Netz ausschalten |
| Gruppen, Standard | welche Gruppen den Zugang nutzen, und ob er der Standard ist (siehe [Zugänge](zugaenge.md)) |

Mit **Testen** liest der Core einmal die Projektliste (eine kleine Seite) und zeigt `ok`, `auth_failed` (Token
abgelehnt), `unreachable` (Adresse nicht erreichbar) oder `not_vikunja` (die Adresse antwortet, aber nicht wie die
Vikunja-API, auch bei einer Weiterleitung). Der Test speichert nichts.

Die Adresse muss **vom Core aus** erreichbar sein, nicht vom Browser. Läuft Lyndrix in einem Cluster, muss jede
Instanz die Adresse erreichen. Gib die Adresse an, unter der die API selbst antwortet: Leitet ein Proxy sie weiter
(zum Beispiel von `http` auf `https`), folgt der Konnektor dieser Weiterleitung nicht.

## 5. Dashboard verbinden

Im Dashboard-YAML heißen die Entities `vikunja/todo.project_<id>`, zum Beispiel `vikunja/todo.project_3`. Wie du
die IDs findest, steht in [Entities und Abfragen](entities-und-abfragen.md). Welcher Zugang für einen Benutzer gilt,
entscheidet der Host (Gruppe, dann Standard).
