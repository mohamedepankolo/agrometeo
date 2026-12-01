#!/bin/bash
rm -f ~/dl.done ~/dl.log ~/agrometeo.tar.gz
nohup bash -c '
for i in $(seq 1 10); do
  rm -f ~/agrometeo.tar.gz
  wget -q -O ~/agrometeo.tar.gz --tries=1 --timeout=90 https://codeload.github.com/mohamedepankolo/agrometeo/tar.gz/refs/heads/main 2>>~/dl.log
  rc=$?
  taille=$(stat -c%s ~/agrometeo.tar.gz 2>/dev/null || echo 0)
  echo "tentative $i: code=$rc taille=$taille" >> ~/dl.log
  if [ $rc -eq 0 ] && [ "$taille" -gt 1000000 ]; then
    if tar tzf ~/agrometeo.tar.gz >/dev/null 2>>~/dl.log; then
      echo "ARCHIVE VALIDE" >> ~/dl.log
      touch ~/dl.done
      exit 0
    fi
    echo "archive incomplete/corrompue, nouvelle tentative" >> ~/dl.log
  fi
  sleep 2
done
echo "ECHEC APRES 10 TENTATIVES" >> ~/dl.log
touch ~/dl.done
' >/dev/null 2>&1 &
disown
echo LAUNCHED
