// Bij elke push: app/ + docker-compose.yml naar de server kopiëren en de container opnieuw bouwen.
// Nodig in Jenkins: plugin "SSH Agent" + SSH-credential 'portfolio-deploy' (zelfde key als portfolio).
// Nodig op de server: rsync, docker compose, app/.env en het netwerk 'proxy-dashboard'.
pipeline {
  agent any

  environment {
    DEPLOY_HOST = 'jason@192.168.0.157'
    DEPLOY_DIR  = '/home/jason/dashboard'
  }

  stages {
    stage('Check') {
      steps {
        sh 'test -s docker-compose.yml && test -d app'
      }
    }
    stage('Deploy') {
      steps {
        sshagent(credentials: ['portfolio-deploy']) {
          sh '''
            SSH="ssh -p 666 -o StrictHostKeyChecking=accept-new"
            $SSH "$DEPLOY_HOST" "mkdir -p '$DEPLOY_DIR'"
            rsync -az --delete --exclude='.env' --exclude='/app/data/' -e "$SSH" app bot docker-compose.yml "$DEPLOY_HOST:$DEPLOY_DIR/"
            $SSH "$DEPLOY_HOST" "cd '$DEPLOY_DIR' && docker compose up -d --build"
          '''
        }
      }
    }
  }
}