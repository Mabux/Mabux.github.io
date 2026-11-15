# NAS Reader

Ein selbst gehosteter RSS-/Atom-Feedreader im Stil von Feedly – schlank genug für jedes NAS
(ein Container, SQLite, ~60 MB RAM).

## Funktionen

- **Feeds abonnieren** per Website- oder Feed-Adresse (Feed wird automatisch erkannt)
- **Kategorien** mit Ungelesen-Zählern, einklappbar, umbenennen/löschen
- **Ansichten:** Heute · Alle Artikel · Später lesen · pro Kategorie · pro Feed
- **Drei Layouts:** Magazin (mit Vorschaubild), Karten, kompakte Liste
- **Leseansicht** mit gut lesbarer Typografie, Weiter/Zurück, „Original öffnen“
- Gelesen/ungelesen, **Später lesen** (Lesezeichen), alle als gelesen markieren,
  optional „beim Scrollen als gelesen markieren“
- **Suche**, Sortierung (neueste/älteste zuerst), Endlos-Scrollen
- **OPML-Import/-Export** (Umzug aus Feedly: *Feedly → Organize → Export OPML*)
- Automatische Aktualisierung im Hintergrund (ETag/Last-Modified, parallel)
- Favicons werden einmal geladen und lokal gespeichert
- HTML der Artikel wird bereinigt (keine Skripte aus Feeds)
- **Hell/Dunkel-Modus**, mobiltauglich, als App auf dem Homescreen installierbar
- **Tastaturkürzel** wie bei Feedly: `j`/`k`, `s`, `m`, `v`, `r`, `Shift+A`, `/`, `g t` … (`?` zeigt alle)
- Optionaler **Passwortschutz** (HTTP Basic Auth)

## Installation auf dem NAS

### Variante A – Portainer (Stack)

1. Ordner `rss-reader/` auf das NAS kopieren, z. B. nach `/volume1/docker/nas-reader`
   (oder das Repo dort klonen).
2. In Portainer: **Stacks → Add stack → Upload/Repository** bzw. den Inhalt von
   `docker-compose.yml` einfügen. Bei „Web editor“ muss `build: .` auf den Ordner zeigen –
   einfacher ist per SSH:
   ```sh
   cd /volume1/docker/nas-reader
   sudo docker compose up -d --build
   ```
3. Im Browser öffnen: `http://<NAS-IP>:8085`

### Variante B – Synology Container Manager

1. Ordner nach `/volume1/docker/nas-reader` kopieren.
2. **Container Manager → Projekt → Erstellen**, Pfad `/docker/nas-reader` wählen,
   „vorhandene docker-compose.yml verwenden“ → Weiter → Fertig.
3. Aufrufen unter `http://<NAS-IP>:8085`.

### Einstellungen (`docker-compose.yml`)

| Variable | Standard | Bedeutung |
|---|---|---|
| `READER_USER` | `admin` | Benutzername für die Anmeldung |
| `READER_PASSWORD` | *(leer)* | Passwort. Leer = keine Anmeldung (nur im Heimnetz verwenden!) |
| `REFRESH_INTERVAL_MINUTES` | `30` | Wie oft alle Feeds abgerufen werden (`0` = nur manuell) |
| `RETENTION_DAYS` | `90` | Gelesene, nicht gemerkte Artikel älter als X Tage werden gelöscht (`0` = nie). Pro Feed bleiben immer die 50 neuesten erhalten. |
| `TZ` | `Europe/Berlin` | Zeitzone |

Alle Daten liegen in `./data/reader.db` (SQLite) – diese Datei sichern, z. B. per Hyper Backup.

### Von außen erreichbar machen

Am besten über den Reverse-Proxy des NAS (Synology: *Systemsteuerung → Anmeldeportal →
Erweitert → Reverse Proxy*), z. B. `https://reader.<deine-domain>` → `http://localhost:8085`,
mit Let's-Encrypt-Zertifikat. **Dann unbedingt `READER_PASSWORD` setzen.**

### Update

```sh
cd /volume1/docker/nas-reader
git pull            # bzw. neue Dateien hineinkopieren
sudo docker compose up -d --build
```

## Entwicklung

```sh
cd rss-reader
pip install -r requirements.txt pytest
uvicorn app.main:app --reload --port 8080   # http://localhost:8080
pytest -q
```

Aufbau:

```
app/main.py      FastAPI: REST-API, Auth, Hintergrund-Aktualisierung
app/feeds.py     Abruf, Feed-Erkennung, Parsing, HTML-Bereinigung, Favicons, OPML
app/db.py        SQLite-Schema und Verbindungen
app/static/      Oberfläche (HTML/CSS/JS ohne Build-Schritt)
tests/           pytest mit lokalem Test-Feedserver
```
