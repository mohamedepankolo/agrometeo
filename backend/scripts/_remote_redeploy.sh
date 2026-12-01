#!/bin/bash
# Mot de passe sudo attendu dans la variable d'environnement SUDO_PASS (jamais en clair ici) :
#   SUDO_PASS=... bash _remote_redeploy.sh
set -e
echo "$SUDO_PASS" | sudo -S docker stop anam-backend
echo "$SUDO_PASS" | sudo -S docker rm anam-backend
echo "$SUDO_PASS" | sudo -S docker run -d --name anam-backend --restart unless-stopped \
  -p 8000:8000 \
  --env-file /home/citadelle/anam_backend.env \
  -v /home/citadelle/anam-data:/data \
  -v /home/citadelle/anam-data/wrf_incoming:/data/wrf_incoming \
  -v /home/citadelle/anam-data/storage:/data/storage \
  anam-backend
# Rattachement au réseau partagé avec sap-frontend (nginx) pour application.meteoburkina.bf :
# un `docker run` ne peut déclarer qu'un seul réseau à la création, celui-ci doit être
# reconnecté après coup à chaque redéploiement, sinon le proxy /api/ casse silencieusement.
echo "$SUDO_PASS" | sudo -S docker network connect meteoburkina-app-gateway anam-backend
echo "$SUDO_PASS" | sudo -S docker ps --filter name=anam-backend --format "{{.Names}}\t{{.Status}}"
