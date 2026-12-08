# Server Dashboard

Zelfgebouwd beheerder dashboard voor mijn Debian-homeserver: monitoring, beheer en beveiliging op één plek, bereikbaar via de browser en installeerbaar als PWA.

## Functies

- **Systeem**: CPU, geheugen, temperatuur, schijven en netwerkverkeer met historiek, plus processen, apt-updates en een speedtest
- **Containers**: Docker-containers starten, stoppen, updaten en hun logs bekijken; image-updates opsporen en opruimen
- **Beveiliging**: dagelijkse CVE-scan met Trivy, SSH-loginbewaking, open poorten en een audit-log
- **Firewall**: UFW-regels bekijken, toevoegen en verwijderen
- **Netwerk**: overzicht van de diensten achter Nginx Proxy Manager
- **Back-ups**: bewaking van back-upmappen en Syncthing
- **Meldingen**: via ntfy, Discord of Telegram, plus een wekelijks overzicht
- **Login**: GitHub OAuth, alleen voor toegestane gebruikers

## Stack

Python · Flask · Gunicorn · Tailwind CSS · Docker · Trivy · Jenkins (CI/CD)

## Installatie

```bash
cp app/.env.example app/.env   # vul de verplichte waarden in
docker network create proxy-dashboard
docker compose up -d --build
```

Het dashboard luistert op poort 5000 binnen het Docker-netwerk `proxy-dashboard` en is bedoeld om achter een reverse proxy te draaien.

## Deploy

Na een push naar `main` haalt Jenkins (op dezelfde server) de code op en herbouwt het de container. Zie de [Jenkinsfile](Jenkinsfile).
