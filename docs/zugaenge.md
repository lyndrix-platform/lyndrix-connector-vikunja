# Zugänge

Ein Zugang ist ein Satz Zugangsdaten für ein Vikunja: Adresse und API-Token. Dieser Konnektor kennt nur
**gemeinsame** Zugänge. Persönliche Zugänge (`/accounts/me`) gibt es nicht, solange das Modell dafür auf der
Plattform nicht freigegeben ist; `account_schema.personal` steht auf `false`.

## Routen

Alle unter `/api/plugins/lyndrix.connector.vikunja`. Jede Route verlangt eine angemeldete Identität (der Core prüft sie).

| Route | Recht | Wirkung |
|---|---|---|
| `GET /accounts` | angemeldet | Liste. Mit `accounts.manage`: alles außer dem Token. Ohne: nur `id`, `label`, `scope`, `default`, **ohne** `groups` und Adresse |
| `PUT /accounts/{id}` | `accounts.manage` | anlegen (`201`) oder ändern (`200`) |
| `DELETE /accounts/{id}` | `accounts.manage` | löschen, das Token wird aus dem Secret-Store gelöscht |
| `POST /accounts/test` | `accounts.manage` | eine authentifizierte Leseanfrage (`GET /api/v1/projects`, eine Seite à 1), antwortet `{"ok": true}` oder `{"ok": false, "error": "<Code>"}` |
| `GET/PUT/DELETE /accounts/me` | angemeldet | immer `404 personal_accounts_not_supported` |

Geprüft wird genau `accounts.manage` (`plugin:lyndrix.connector.vikunja:accounts.manage`), nicht `api:write`.

Eine Zugangsdarstellung mit Verwaltungsrecht:

```json
{
  "id": "intern", "label": "Intern", "scope": "shared", "default": true,
  "groups": ["familie"], "url": "https://vikunja.example", "verify_tls": true,
  "has": {"token": true}, "created_at": 1765000000, "updated_at": 1765000100
}
```

## Felder beim `PUT`

| Feld | Anlegen | Ändern |
|---|---|---|
| `label` | Pflicht, 1 bis 80 Zeichen | fehlt = bleibt |
| `url` | Pflicht | fehlt = bleibt |
| `token` | Pflicht | **fehlt = bleibt**, Text = ersetzt, **`null` = löschen** |
| `verify_tls` | Standard `true` | fehlt = bleibt |
| `groups` | Standard `[]`, höchstens 64 Namen mit je höchstens 128 Zeichen | fehlt = bleibt |
| `default` | Standard `false`; `true` nimmt den Standard allen anderen | fehlt = bleibt |

Ein unbekanntes Feld ist ein Fehler. Das Token kommt nie zurück: Die Antwort nennt nur `has.token` und
`updated_at`. Löschst du das Token (`null`), meldet der Zugang `auth_failed` („Kein Token hinterlegt“), bis du ein
neues einträgst.

Höchstens 500 Zugänge. Die Adresse wird geprüft: `http`/`https`, ein Host, höchstens 2048 Zeichen, keine
Zugangsdaten (`user:pass@`), kein Query, kein Fragment. **Der Server ruft diese Adresse auf.**

## Fehlerformat

Jede Zugangsroute antwortet bei Fehlern mit

```json
{"error": {"code": "invalid_url", "message": "the address must not contain credentials", "field": "url"}}
```

| Status | `code` |
|---|---|
| 400 | `invalid_json` |
| 403 | `forbidden` (fehlt `accounts.manage`) |
| 404 | `unknown_account`, `personal_accounts_not_supported` |
| 409 | `too_many_accounts` |
| 413 | `body_too_large` (über 32 KiB) |
| 422 | `required`, `invalid_field`, `invalid_id`, `invalid_url`, `unknown_field`, `invalid_body` (mit `field`, wo es passt) |
| 503 | `secret_store_failed` (Vault nicht erreichbar; es wurde nichts geändert) |

Eine fehlende oder ungültige Anmeldung beantwortet der Core selbst (`401`, Format des Cores).

## Welche Gruppe sieht was

Welchen Zugang ein Benutzer bekommt, entscheidet der Host: gemeinsamer Zugang einer seiner Gruppen (bei mehreren
die kleinste ID), sonst der Standard, sonst keiner. Die Gruppen pflegst du hier am Zugang (`groups`).

## Nach einer Änderung

Jede Änderung meldet der Konnektor lokal als `dash:accounts` (vollständige Liste ohne Geheimnisse) und an die
anderen Core-Instanzen als `dash:accounts_changed` (ohne Inhalt, `cluster=True`). Jede Instanz liest die Tabelle neu.
Ändern sich Adresse, TLS-Einstellung oder Token, vergisst jede Instanz, was sie von diesem Zugang wusste, meldet
`phase: idle` (ein abgelehntes Token ist damit vergessen) und fragt neu ab, wenn ein Dashboard den Zugang noch
braucht. Eine Änderung nur an Bezeichnung, Gruppen oder Standard lässt die Abfrage in Ruhe.

## Wo was liegt

- **Metadaten:** Tabelle `vikunja_connector_accounts` in der gemeinsamen Datenbank (ID, Bezeichnung, Adresse,
  TLS-Schalter, Gruppen, Standard, „Token vorhanden“, Zeitstempel). Kein Token.
- **Token:** Secret-Store des Cores (Vault), Schlüssel `vikunja_account_token.<id>`. Es wird beim ersten Lesen gelesen und
  nur so lange im Speicher gehalten, wie der Zugang aktiv ist (bis zum Nachlauf-Ende).
