# Guida all'uso di Proxy-Library

Prima di cominciare, installa l'app seguendo l'[avvio rapido](../README.md#avvio-rapido). Usa sempre lo stesso indirizzo privato, così il browser ritrova il nome, l'installazione e i permessi salvati per quell'indirizzo.

## 1. Apri o installa l'app sul telefono

Per usare l'app dal browser basta l'indirizzo del server sulla rete fidata. Per PWA e notifiche usa un indirizzo **HTTPS privato** raggiungibile dal telefono, per esempio quello configurato tramite Tailscale.

- **iPhone.** Apri l'indirizzo in Safari. Nel menu **Condividi**, scegli **Aggiungi alla schermata Home**, attiva **Apri come app web** se disponibile e tocca **Aggiungi**. Avvia Proxy-Library dalla nuova icona. [Guida Apple](https://support.apple.com/it-it/guide/iphone/iphea86e5236/ios).
- **Android.** Apri l'indirizzo in Chrome. Se nelle **Impostazioni** di Proxy-Library compare **Installa Proxi Library**, toccalo e conferma l'installazione. In alternativa usa il menu di Chrome **Installa e crea scorciatoia**, quindi **Installa**. [Guida Chrome](https://support.google.com/chrome/answer/9658361?co=GENIE.Platform%3DAndroid&hl=it).

Alla prima apertura, la schermata **Come ti chiami?** compare dopo lo splash. Inserisci il nome e tocca **Continua**, oppure usa **Salta**. Il nome è salvato nel browser e compare accanto alle richieste. Puoi cambiarlo da **Impostazioni → Profilo di questo browser → Salva nome**.

## 2. Scegli la sorgente

Nello **Store**, tocca **Proxi-Mornye** o **Amazon (Lucida)** sotto la ricerca. Puoi impostarla anche in **Impostazioni → Sorgente di ricerca → Salva impostazioni**.

| Sorgente | Quando usarla |
| --- | --- |
| **Proxi-Mornye** | È la scelta consigliata per l'uso normale per via del catalogo più ampio. Offre FLAC e la richiesta Dolby Atmos. La disponibilità dipende dal contenuto e dal provider. |
| **Amazon (Lucida)** | È un'alternativa funzionante per i contenuti che trovi su lucida.to. Il catalogo è molto più ristretto rispetto a Proxi-Mornye e lo sheet offre FLAC. Se la sessione va preparata, usa **Impostazioni → Sessione lucida.to → Prepara**. |

## 3. Esplora lo Store e cerca

1. Tocca **Home** per tornare allo **Store**. In **Artisti più ascoltati**, scorri le card o usa le frecce. Seleziona un artista per vederne le **Ultime uscite** e tocca il nome per aprire la sua pagina.
2. In **Consigliati per te**, scegli **Gusti** per partire dagli ascolti rappresentati in libreria, oppure **Casuale** per esplorare. Usa **Aggiorna** per rinnovare i consigli e la selezione del carosello.
3. Per cercare, usa **Cerca artista, brano o album** nello Store o la scheda **Cerca**. Scrivi un nome o un titolo, quindi tocca **Cerca**. Tocca il nome di un artista nei risultati per aprirne la pagina, oppure il titolo di un album o brano per aprire l'anteprima.

## 4. Apri una pagina artista e segui le uscite

1. La pagina artista mostra la foto e, quando verificato e disponibile, il logo ufficiale di Apple Music. Altrimenti mostra il nome.
2. Scorri le sezioni, per esempio **Ultime uscite**, **Album**, **Singoli ed EP** o **Brani popolari**. **Vedi tutto** apre la raccolta completa della sezione. Dove compare **Dal più recente**, toccalo per invertire l'ordine.
3. Tocca **Segui** con il segno **+**. Il segno di spunta indica che stai seguendo l'artista. Le nuove uscite trovate appaiono in **Dagli artisti che segui** nello Store. Tocca di nuovo **Segui** per smettere di seguirlo.

## 5. Scegli le tracce e il formato

1. Apri l'album o il brano. Attendi che l'anteprima mostri le tracce. Per un brano singolo, tocca il titolo dell'album, quando disponibile, per aprire l'edizione intera.
2. Seleziona le tracce che vuoi scaricare. Nell'album puoi usare **Seleziona tutte** e **Deseleziona tutte**. Il segno **✓** indica **Già presente** in libreria. Le tracce già presenti per il formato richiesto restano escluse dalla selezione utile. Un album **Presente in parte** può avere altre tracce da scaricare.
3. Tocca **Scarica FLAC** per un file senza perdita di qualità. Con Proxi-Mornye viene tentato per primo Hi-Res Lossless, poi Lossless quando necessario. Tocca **Scarica Dolby Atmos** con Proxi-Mornye per richiedere il formato immersivo. L'indicazione di disponibilità nell'anteprima è orientativa. Il file trasferito deve superare la validazione Dolby Atmos prima della pubblicazione.
4. Conferma quando richiesto. Apri **Download** per seguire il lavoro.

## 6. Segui la coda e ricevi le notifiche

1. In **Download** trovi i lavori attivi e lo stato delle singole tracce. I download in corso continuano dal server mentre cambi schermata.
2. Se compare **Download sospesi per …**, attendi il conto alla rovescia. I lavori con una scadenza valida possono ripartire automaticamente, fino a tre riprese automatiche. Se il lavoro resta fermo dopo i tentativi disponibili, usa **Riprova download** quando è disponibile. Le tracce già pubblicate vengono conservate.
3. Per vedere i download registrati dopo la pubblicazione, apri **Recenti**.
4. Per ricevere notifiche, apri l'app dall'indirizzo HTTPS privato. Su iPhone, aprila dalla schermata Home. Vai in **Impostazioni → Notifiche su questo dispositivo**, seleziona **Esiti dei download**, tocca **Attiva notifiche** e consenti le notifiche nel browser. **Invia notifica di prova** verifica il dispositivo. Le notifiche richiedono che l'origine e le chiavi Web Push siano configurate sul server. Il Compose ZimaOS include le variabili facoltative `PROXI_PUSH_ORIGIN`, `PROXI_VAPID_SUBJECT` e `PROXI_VAPID_KEY_FILE`.

## 7. Impostazioni, tema e file

- **Tema.** I colori chiari e scuri seguono la preferenza del sistema. Per cambiarli, modifica l'aspetto nelle impostazioni del dispositivo.
- **Suono di apertura.** In **Impostazioni → Audio dell’app**, deseleziona **Suono di apertura** e premi **Salva impostazioni** per disattivarlo. Con il suono attivo, se il browser richiede un gesto, viene usato il primo tocco entro 2,5 secondi dall'apertura. La copia audio è locale.
- **Destinazione.** In **Impostazioni** seleziona **Destinazione predefinita**. La **Cartella nella libreria** è facoltativa e viene aggiunta sotto il volume scelto.
- **File.** I download sono in `Artists/<Artista>/<Album>/` nella destinazione selezionata. Per esempio `/music/Artists/Artista/Album/01 - Brano.flac`. Su ZimaOS, `/music` è il percorso interno del container. Il Compose lo collega a `/DATA/Media/Music` sul server.
- **Navidrome.** Configura Navidrome per leggere la stessa cartella sul server. Dopo la pubblicazione, attendi la scansione configurata in Navidrome oppure avviane una con i comandi della tua installazione, per esempio `navidrome scan` dal suo ambiente di esecuzione. [Guida alla scansione Navidrome](https://navidrome.org/docs/usage/admin/cli/scan/).

## 8. Aggiorna mantenendo dati e musica

1. Individua il file Compose e i percorsi dei volumi usati dall'installazione esistente.
2. Esegui `docker compose pull` e poi `docker compose up -d --force-recreate` dalla directory del progetto Compose. Con il file ZimaOS specificato a mano, usa `docker compose -f compose.zimaos.yaml` in entrambi i comandi.
3. Riapri l'app sulla stessa porta. Il riavvio del solo container non scarica una nuova immagine. Mantieni i mount `/data` e `/music` collegati alle stesse cartelle del server.

## Problemi comuni

| Cosa vedi | Cosa fare |
| --- | --- |
| **Verifica Cloudflare richiesta** | Usa **Apri browser virtuale** nell'avviso, completa il controllo e torna all'app. Per una sessione Lucida da preparare, usa **Impostazioni → Sessione lucida.to → Prepara** e, se compare, **Apri browser remoto**. |
| **Download sospesi per …** | Attendi la scadenza indicata e controlla **Download**. Se il tentativo automatico è esaurito e **Riprova download** è attivo, usalo per le tracce mancanti. |
| **Già presente** o **Presente in parte** | Apri l'anteprima e verifica le spunte per traccia. Seleziona le mancanti. Se hai spostato la libreria, controlla che il volume musicale corretto sia montato. |
| **Attiva notifiche** non è disponibile | Verifica di usare l'URL HTTPS privato previsto per Web Push e che il browser supporti il servizio. Su iPhone apri l'app installata dalla schermata Home. |
| Il download è nei **Recenti**, ma manca in Navidrome | Controlla che Navidrome legga la cartella host associata a `/music` o al volume selezionato. Esegui o attendi una scansione di Navidrome. |
