# Hinweise für Claude

## Zugriff aufs NAS / internes LAN
- Cloud-Sitzungen kommen nicht direkt ins LAN (192.168.0.x). Öffentlich erreichbar sind z. B.
  `https://gitea.mabux.synology.me` und `https://mabux.synology.me`.
- Auf dem NAS läuft eine dauerhafte Claude-Code-Sitzung **„NAS-Claude“** (Portainer, per Remote Control verbunden).
  Wenn etwas im LAN/auf dem NAS nötig ist (Gitea intern, Portainer, Docker, Deploy), diese Sitzung nutzen:
  mit `list_sessions` (mine: true) nach dem Titel „NAS-Claude“ suchen und per `send_message` beauftragen.
  `ListAgents` allein zeigt sie nicht zuverlässig an.
