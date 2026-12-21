# Proxy-Library

Proxy-Library è un'app self-hosted per cercare musica e organizzare i download nella libreria di casa. È pensata per l'uso familiare su una LAN fidata o tramite Tailscale. L'installazione va mantenuta privata. Il repository si chiama `proxi-library` e nell'interfaccia compare **Proxy-Library**.

<p>
  <img src="docs/images/store-light.jpeg" alt="Store con il carosello Artisti più ascoltati" width="220">
  <img src="docs/images/artist-apple-logo.png" alt="Pagina artista con logo ufficiale e pulsante Segui" width="220">
  <img src="docs/images/album-preview.jpeg" alt="Anteprima album con formati e tracce già presenti" width="220">
</p>

## Cosa puoi fare

- Esplorare **Consigliati per te**, **Artisti più ascoltati** e le ultime uscite. Cercare artisti, album e brani.
- Aprire la pagina di un artista, vedere il logo ufficiale quando disponibile e usare **Segui** per ritrovarne le uscite.
- Aprire un album o un brano, scegliere le tracce e riconoscere quelle già in libreria dal segno di spunta.
- Scaricare FLAC alla qualità migliore disponibile. Con **Proxi-Mornye** puoi richiedere anche Dolby Atmos. Il file viene validato prima della pubblicazione.
- Controllare la coda, attendere la ripresa automatica in caso di sospensione temporanea e ricevere notifiche sull'esito dei download.
- Installare la PWA sul telefono e disattivare **Suono di apertura** dalle impostazioni.

## Avvio rapido

### Docker Compose

1. Clona il ramo con la versione descritta in questa guida.

   ```bash
   git clone --branch newEngine-ui https://github.com/sx273/proxi-library.git
   cd proxi-library
   ```

2. Controlla [compose.yaml](compose.yaml). Per scegliere percorsi diversi, imposta `MUSIC_LIBRARY_PATH` per la musica e `UI_APP_DATA_PATH` per i dati. I valori predefiniti sono `./music` e `./app-data-ui`, montati nel container come `/music` e `/data`.
3. Scarica l'immagine del ramo e avvia il container.

   ```bash
   docker compose pull
   docker compose up -d
   ```

4. Apri `http://IP_DEL_SERVER:6068` dalla rete fidata. Sul server puoi usare `http://localhost:6068`. Se imposti `UI_APP_PORT`, usa quella porta al posto di `6068`.

### ZimaOS

1. Apri l'**App Store** di ZimaOS e usa l'installazione personalizzata per importare [compose.zimaos.yaml](compose.zimaos.yaml). [Istruzioni ZimaOS](https://www.zimaspace.com/docs/zimaos/casaos-to-zimaos-migration).
2. Verifica che `/DATA/Media/Music` sia la cartella musicale e che `/DATA/AppData/proxi-library-mornye-ui` sia la cartella persistente dei dati. Adatta i percorsi sul lato host alla tua installazione.
3. Installa l'app e aprila dal riquadro di ZimaOS o da `http://IP_DI_ZIMAOS:6070`.

### Primo avvio

1. In **Come ti chiami?**, inserisci il nome e tocca **Continua**, oppure scegli **Salta**. Il nome serve ad attribuire le richieste di download.
2. In **Impostazioni**, seleziona **Proxi-Mornye** come **Sorgente di ricerca** e verifica **Destinazione predefinita**. Conferma con **Salva impostazioni**. **Amazon (Lucida)** resta un'alternativa per i contenuti disponibili su Lucida.
3. Dallo **Store**, cerca un artista, un album o un brano e apri l'anteprima per scegliere le tracce.

### Aggiornamento

Dalla directory del Compose usato per installare l'app, scarica la nuova immagine e ricrea il container mantenendo i volumi.

```bash
docker compose pull
docker compose up -d --force-recreate
```

Se usi il file ZimaOS direttamente da terminale, aggiungi `-f compose.zimaos.yaml` dopo `docker compose` in entrambi i comandi. Un semplice riavvio riusa l'immagine già installata.

### Dove finiscono i file

I file vengono salvati nella destinazione selezionata sotto `Artists/<Artista>/<Album>/`. Per esempio `/music/Artists/Artista/Album/01 - Brano.flac`. La **Cartella nella libreria**, se impostata, precede `Artists/`. Per indicizzare i download con Navidrome, fai leggere a Navidrome la stessa cartella musicale sul server.

La [guida passo passo](docs/functions.md) spiega anche l'installazione PWA, le notifiche, le sorgenti e la risoluzione dei problemi più comuni.

## Crediti

- Proxi-Mornye usa [Mornye](https://pypi.org/project/mornye/) e le sue estensioni. Amazon (Lucida) usa [lucidadl](https://github.com/Jude-A/lucidadl) per lucida.to.
- Il suono di apertura è un adattamento di *Soft Startup Sound* di 47313572, con licenza Pixabay Content License. [Fonte e licenza](CREDITS.md).

## Disclaimer legale

Progetto personale a scopo illustrativo. Gli autori del progetto non si assumono responsabilità per l'uso che ne viene fatto. Usa l'app nel rispetto della legge, dei diritti d'autore e delle condizioni dei servizi utilizzati.

Gli artisti, le canzoni, i nomi, i loghi e le copertine mostrati negli screenshot e negli esempi non sono correlati al progetto e appartengono ai rispettivi proprietari. Sono presentati esclusivamente a scopo illustrativo e non implicano affiliazione, sponsorizzazione o approvazione.
