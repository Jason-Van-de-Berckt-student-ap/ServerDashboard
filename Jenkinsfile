// Deploy op dezelfde server: de bestaande map is een git-clone met .env en data/ erin,
// dus die blijven staan; alleen de code wordt bijgewerkt en de container herbouwd.
pipeline {
    agent any

    environment {
        DEPLOY_DIR = '/home/jason/dashboard' // pas aan naar de map met docker-compose.yml op de server
    }

    // shortcut: pollen elke 5 min, zodat Jenkins niet vanaf internet bereikbaar moet zijn; overstappen op een GitHub-webhook als je direct wilt deployen
    triggers { pollSCM('H/5 * * * *') }

    options { disableConcurrentBuilds() }

    stages {
        stage('Deploy') {
            steps {
                sh '''
                    cd "$DEPLOY_DIR"
                    git pull --ff-only
                    docker compose up -d --build
                    docker image prune -f
                '''
            }
        }
    }
}
