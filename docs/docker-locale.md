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

## Coda e volumi aggiuntivi

Usare un solo processo dashboard per DASHBOARD_DATA e montare quella directory su un volume persistente. Il browser si sincronizza con GET /api/jobs e GET /api/jobs/events. Con un reverse proxy, consentire lo streaming SSE su /api/jobs/events. La dashboard usa anche polling quando SSE non è disponibile.

MUSIC_ROOT resta la destinazione predefinita. Il mount Docker /music deve essere presente. NAVIDROME_MUSIC_ROOT, se configurato, è una radice di sola indicizzazione. Per radici aggiuntive, montare ciascun percorso esplicitamente e impostare PROXI_LIBRARY_STORAGES con un array JSON, ad esempio [{"id":"archivio","path":"/media/archivio","writable":true}]. Creare sul volume, prima dell’avvio, il file .proxi-volume-id contenente il valore dell’ID, in questo caso archivio. Usare "writable": false per una radice di sola lettura. I mount rimangono compatibili con Navidrome attraverso i percorsi host esistenti. Non occorre spostare la musica.

La dashboard offre la scelta della destinazione predefinita e la selezione manuale per download quando sono configurati più volumi scrivibili. L’opzione automatica sceglie il volume online con più spazio libero e il job conserva la scelta. PROXI_STORAGE_BYTES_PER_TRACK imposta la riserva stimata, con 128 MiB per traccia come valore iniziale. Il target deve supportare hard link, flock e fsync. Un volume con identità diversa rimane offline per l’applicazione. In caso di sostituzione amministrativa del disco, usare un nuovo ID e una nuova radice esplicita per i nuovi job.

| Variabile | Predefinito | Intervallo |
|---|---:|---:|
| PROXI_DOWNLOAD_ALBUMS | 1 | 1–4 |
| PROXI_DOWNLOAD_TRACKS | 2 in Mornye, 3 in Lucida | 1–8 |
| PROXI_DOWNLOAD_TRACKS_<PROVIDER> | Limite generale per tracce | 1–8 |
| PROXI_DOWNLOAD_VALIDATION | 2 | 1–8 |

Per il limite di un provider usare il nome in maiuscolo, con trattini sostituiti da underscore, ad esempio PROXI_DOWNLOAD_TRACKS_TIDAL_WEB. Un tentativo per provider occupa uno slot condiviso. Mornye usa inoltre un solo tentativo nativo per isolare broadcaster, bridge e verifica browser. La validazione può procedere in parallelo con i trasferimenti e con la validazione di altri job.

## Web Push su origine privata

Su ZimaOS Tailscale Serve termina HTTPS e inoltra alla porta 6070. Il Compose di riferimento conserva il mapping 6070 → 6067. Impostare le variabili nell’ambiente Compose o nel relativo file .env.

| Variabile | Valore |
|---|---|
| `PROXI_PUSH_ORIGIN` | Origine HTTPS esatta mostrata dal browser, ad esempio `https://zima.example.ts.net`. La porta 6070 appartiene al backend. Con origine vuota Web Push resta disattivato. |
| `PROXI_VAPID_SUBJECT` | Contatto VAPID, ad esempio `mailto:admin@example.net` o un URL HTTPS. |
| `PROXI_VAPID_KEY_FILE` | Percorso PEM nel container. Il riferimento ZimaOS usa `/data/vapid/private.pem` per impostazione predefinita. |

Con origine, contatto e percorso configurati, Proxi Library genera al primo avvio una chiave P-256 con permessi 0600 e la pubblica in modo atomico. Gli avvii successivi riutilizzano la chiave valida. Una chiave illeggibile, non valida o su una curva diversa sospende Web Push e viene preservata per la diagnosi o il ripristino.

Nel Compose ZimaOS `/data/vapid/private.pem` corrisponde a `/DATA/AppData/proxi-library-mornye-ui/vapid/private.pem`. Conservare l’intera AppData tra aggiornamenti e ricreazioni del container e includerla nei backup privati. Il volume contiene anche le sottoscrizioni e il registro delle consegne in DASHBOARD_DATA. Eliminare l’intera AppData azzera lo stato e genera una nuova chiave al successivo avvio configurato. Una rotazione richiede di riattivare le sottoscrizioni dei dispositivi.

Nel browser aprire Impostazioni e attivare le notifiche con il pulsante. Le preferenze esiti download e uscite seguite sono per dispositivo. Il browser e il server devono poter raggiungere il servizio push associato alla sottoscrizione. Il service worker ha scope radice e gestisce soltanto push e click. I link aprono o focalizzano l’app sull’origine privata. In assenza della configurazione VAPID, coda e Home continuano a funzionare.

Su iOS e iPadOS 16.4 o successivi la richiesta del permesso deve partire da un gesto nell’app aggiunta alla schermata Home. Android e desktop usano PushManager quando il browser lo espone in un contesto sicuro. La consegna può dipendere dalle impostazioni di notifica, dal browser e dal sistema operativo. [WebKit](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/), [MDN PushManager](https://developer.mozilla.org/en-US/docs/Web/API/PushManager/subscribe).

Il worker registra le consegne per evento e dispositivo. In caso di interruzione tra l’accettazione remota e il salvataggio dell’esito, il retry usa lo stesso Topic e lo stesso tag della notifica. Il browser può sostituire la notifica già visibile. La prova in Docker usa trasporti sintetici e non invia notifiche ai servizi esterni.
