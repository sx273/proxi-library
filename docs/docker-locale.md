# Docker locale su Ubuntu

Dal checkout `newEngine-ui`, installare Docker nel terminale Ubuntu se assente.

```sh
sudo apt-get update
sudo apt-get install docker.io docker-compose-v2 docker-buildx
sudo systemctl enable --now docker
sudo docker info --format '{{.ServerVersion}}'
```

Il gruppo Docker concede privilegi equivalenti a root. I comandi qui usano `sudo` senza cambiare i gruppi dell’utente. Con un daemon già accessibile all’utente, eseguire lo script direttamente.

```sh
sudo ./scripts/proxi-local config
sudo ./scripts/proxi-local build
sudo ./scripts/proxi-local up
sudo ./scripts/proxi-local test
sudo ./scripts/proxi-local logs -f
sudo ./scripts/proxi-local down
```

L’interfaccia risponde su [localhost:16067](http://127.0.0.1:16067). Per cambiare porta usare `sudo env LOCAL_PROXI_PORT=16068 ./scripts/proxi-local up` e la stessa variabile per `test`. Lo smoke test verifica API, HTML e JavaScript e riporta le versioni installate. Non avvia trasferimenti musicali.

Il progetto e l’immagine locali si chiamano `proxi-library-local`. Il container usa il Dockerfile e l’entrypoint comuni, inclusi Xvfb/Chromium, FFmpeg e MediaInfo. L’override locale fissa Mornye a 2.3.6 e pubblica la porta solo su loopback. I mount git-ignorati `app-data/local` e `music/local` contengono rispettivamente database, configurazione e sessioni locali, e la libreria di prova. Restano disponibili dopo `down`. Non montare percorsi di produzione.

Le estensioni seguono installazione e aggiornamento dal registro Mornye all’avvio, come in produzione. Confrontare l’inventario stampato da `test` con quello ZimaOS. La versione Amazon di riferimento è 2.3.21. Il registro può fornire una versione successiva e lo script non forza un downgrade.

Le sessioni partono vuote. Per un provider che richiede accesso, usare la procedura di autenticazione offerta dall’app o dal provider. Se la procedura apre il browser remoto, completarla nel noVNC dell’istanza locale. Il comando `curl --fail http://127.0.0.1:16067/api/access` consulta lo stato dell’accesso. Conservare cookie e sessioni esclusivamente nei dati locali e rispettare le eventuali sospensioni. Non copiare le sessioni di ZimaOS.


I target Docker di produzione e locale usano Node 22. Le restrizioni di scrittura delle estensioni sono attive con `MORNYE_EXT_ALLOW_ANY_WRITE=0`. La finestra Chromium può essere mostrata in noVNC quando il provider richiede una verifica.

Gli osservatori diagnostici sono disattivati per impostazione predefinita. Per attivarne uno durante una verifica, aggiungere la relativa variabile con valore `"1"` alla sezione `environment` del servizio in un override Compose. Le variabili disponibili sono `PROXI_AMAZON_ATMOS_TRACE`, `PROXI_APPLE_ATMOS_TRACE`, `PROXI_TIDAL_ATMOS_TRACE` e `PROXI_FLAC_TRACE`. Rimuovere l’override al termine della verifica.
