#!/bin/bash
# Mot de passe sudo attendu dans la variable d'environnement SUDO_PASS (jamais en clair ici) :
#   SUDO_PASS=... bash _remote_build.sh
rm -f ~/build.done ~/build.log
nohup bash -c '
echo "$SUDO_PASS" | sudo -S docker build -t anam-backend ~/anam > ~/build.log 2>&1
echo $? >> ~/build.log
touch ~/build.done
' >/dev/null 2>&1 &
disown
echo LAUNCHED
