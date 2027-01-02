# Stato della revisione

Le Fasi 1–5 sono completate e verificate nell’ambiente locale. Le Fasi 6–8 sono implementate e verificate nell’ambiente Docker locale.

## Fase 1 completata nell’ambiente locale

Base Git `newEngine-ui:d2481f4`. Riferimento precedente `newEngine:2b2b5b6`. La working tree contiene i cambiamenti delle Fasi 1–5. `artist_experience_plan.txt`, `artist_page_mockup.PNG` e `diagnostica_atmos.py` restano file locali preservati.

- Piano e matrice iOS, Android e desktop in REVISION_PLAN.md, con decisioni in DECISIONS.md e criteri in REGRESSION_CASES.md.
- Copia originale del rapporto in `docs/private/`, modalità 0400 ed esclusioni Git e Docker. Registro iniziale con 545 ID in BUG_TRIAGE.md.
- Mornye-Python 2.3.6 fissato nelle dipendenze Docker. Manifest di 15 estensioni rilevati nel container fermo. Bugs Music 2.0.7 confermato. I manifest identificano la fotografia di riferimento, i bundle completi non sono archiviati.
- Tre ambienti temporanei Docker, senza rete esterna e con volumi effimeri. Benchmark eseguiti per GET HTML e fixture di dieci tracce. Valori e limiti in BENCHMARKS.md.
- Diagnostica temporale opzionale con `PROXI_TIMING=1`. I tempi del tentativo Mornye comprendono anche attese ed elaborazioni interne.
- Suite Python offline con profilo vuoto sul commit base e sulla copia di lavoro. In entrambi i casi 174 passati e 4 falliti perché Utilities non è installata. Con il solo codice Utilities 1.1.8 in un profilo temporaneo, 178 Python e 6 JavaScript passati sia sul commit base sia sulla copia di lavoro. Per la copia di lavoro la diagnostica era attiva. Restano 8 avvisi FastAPI sulle API startup/shutdown deprecate.
- Validazione fsguard e netguard in Docker tramite preload delle guardie installate. Scrittura consentita nel percorso autorizzato, scrittura esterna bloccata e connessione loopback bloccata dalla guardia. Il controllo verifica questi comportamenti in isolamento.
- Produzione ZimaOS e libreria reale intatte. Nessun download musicale, commit o push.

Le prove su dispositivi iOS e Android, il profilo con provider attivi e i tempi audio end-to-end appartengono alle fasi pertinenti. Qualsiasi prova reale resta subordinata alla verifica di Retry-After anche nei retry interni.

## Fase 2 completata nell’ambiente locale

La fixture ha riprodotto i duplicati prima della correzione. Il fallback ritentava la traccia incerta e il passaggio finale pubblicava sia il FLAC incerto sia quello associato quando avevano hash diversi.

- L’associazione usa prove tecniche e di identità, accetta variazioni editoriali compatibili e rifiuta le varianti incompatibili. Il fallback chiede solo tracce rimaste senza un risultato affidabile.
- Il publisher riusa ricevute per registrazione e formato all’interno della destinazione e riconosce i file preesistenti con identità leggibile nello stesso album. Se manca un identificativo stabile il riscontro è limitato a edizione e posizione compatibili. Il lock di pubblicazione non prenota il trasferimento tra due job simultanei.
- I risultati incerti sono recuperabili fuori dall’indice. Lo staging, il journal e i link atomici proteggono audio ed LRC, anche quando due pubblicazioni si sovrappongono. La destinazione deve supportare hard link, flock e fsync. La ripresa viene verificata dopo un’interruzione simulata, senza prove live sulla topologia di storage ZimaOS.
- Build incrementale `proxi-library-phase2:verify` su Mornye 2.3.6 e smoke HTTP nell’immagine locale, con startup delle estensioni escluso. Suite offline con Utilities e diagnostica attiva, 188 Python e 6 JavaScript passati. Restano 8 avvisi FastAPI sulle API startup/shutdown. Dettagli in REGRESSION_CASES.md e BENCHMARKS.md. UI invariata, prove iOS/Android su dispositivi rinviate alle fasi pertinenti.

## Fase 3 · Tracklist e arricchimento

Preview Mornye con cache di 60 s e ricerca con TTL di 15 s. Le richieste uguali condividono il lavoro e l’ownership viene ricalcolata. La verifica Atmos supplementare parte dopo il rendering e aggiorna solo il pannello corrente. Le azioni rapide che attendono la verifica aprono il pannello con FLAC disponibile. Test mirati in Docker con Utilities, 22 Python e 6 JavaScript superati.

## Fase 4 · Motore Mornye

Test mirati offline con Utilities, 136 Python e 6 JavaScript superati. Amazon Atmos usa direttamente DownloadService senza aprire un secondo client. Il report Atmos evita una scansione ricorsiva inutilizzata. Il percorso FLAC limita l’associazione dei candidati e controlla i riferimenti parziali. La validazione JOC/dec3 rimane obbligatoria. Il pannello mostra la copertura segnalata per traccia. Getting Older è il riferimento positivo. LOCURA (Jam) è il caso negativo e FERITE il caso parziale, secondo le indicazioni dell’utente.

## Fase 5 · Sospensioni

Test mirati su attese, circuito, catalogo ed esiti Atmos, 57 Python e 7 JavaScript. Dopo l’aggiunta delle verifiche sul client HTTP Mornye e sul preload del bridge, 10 test Python del registro e 8 JavaScript superati. HTTP 429 con Retry-After di 10700 secondi mantiene la scadenza oltre 300 e 900 secondi. Il controllo si applica al client Python nativo, al limite globale, al bridge Node HTTP/HTTPS e al catalogo. Il test di riavvio ricrea il limiter e svuota la memoria del registro.


## Chiusura del blocco 3–5

Suite offline finale con Utilities e diagnostica attiva, 205 Python e 8 JavaScript passati. Restano 8 avvisi FastAPI sulle API startup/shutdown. Immagine Docker incrementale `proxi-library-phase5:verify`, id `sha256:c03757bc00762929f96183e8396abe400bb82e9435bbf041a748609911951762`. Smoke HTTP della dashboard riuscito con startup delle estensioni escluso. Controlli fsguard, netguard e integrazione del preload superati. Il benchmark del probe differito registra 13,622 ms contro 114,527 ms con 100 ms di latenza supplementare artificiale. Vedere BENCHMARKS.md per le altre misure e DECISIONS.md per le dipendenze dalle API interne Mornye.

Il riferimento per le modifiche locali resta d2481f4. La suite mobile usa Chromium emulato. I test su dispositivi fisici e i download reali devono ancora essere svolti. Prima di prove reali verificare i trasporti effettivi dei provider e dei servizi di firma, compresa la propagazione degli header Retry-After.

## Limitazioni residue

- I benchmark sono sintetici. Restano da misurare i download end-to-end e da verificare la disponibilità reale dei provider e la compatibilità su dispositivi iOS e Android fisici.
- Prima di prove reali verificare i trasporti specifici delle estensioni, i servizi di firma e la propagazione di Retry-After ai retry interni. Rivalidare le integrazioni con le API interne prima di aggiornare Mornye.
- Lo storage reale di ZimaOS resta da verificare per hard link, flock e fsync. La pubblicazione protegge i file. Il blocco 6–8 aggiunge le prenotazioni dei trasferimenti tra job.

## Fase 6 · Coda persistente

SQLite registra le tracce, le selezioni, le transizioni, le prenotazioni e le revisioni. L’esecutore mantiene in memoria i task e i controlli di cancellazione. Un lock del profilo impedisce a due esecutori di usare la stessa coda. Al riavvio i job interrotti tornano in coda, le cancellazioni pendenti si chiudono e le ricevute di pubblicazione evitano di trasferire di nuovo i file già pubblicati. Snapshot HTTP, SSE con revisioni e polling consentono riapertura e sincronizzazione tra dispositivi.

JobQueue e JobControl nativi gestiscono le transizioni e il conteggio dei risultati del proprio worker. QueueService gestisce richieste e repository Mornye. Le prenotazioni transazionali su registrazione e formato, la riconciliazione delle ricevute Proxi e i job Lucida richiedono un’unità transazionale comune. SQLite Proxi la fornisce e il trasferimento Mornye continua a usare le API native. I test mirati hanno verificato invii concorrenti, riapertura, cancellazione e rifiuto delle prenotazioni sovrapposte.

## Fase 7 · Libreria su più volumi

L’indice SQLite usa radici esplicite e dà precedenza alle radici annidate. Il volume offline o sostituito conserva i suoi record e interrompe la verifica di presenza. Ogni job mantiene destinazione e identità del volume, con controlli prima della creazione della cartella e durante la pubblicazione. La scelta automatica è opzionale. L’ammissione del job riserva spazio per dispositivo e il worker ricontrolla lo spazio effettivo. I test mirati coprono l’indice al riavvio, radici annidate, sostituzione del volume con contenuto e riconnessione. Vedere docker-locale.md per i mount.

## Fase 8 · Concorrenza

I limiti per album, tracce, singolo provider e validazione si configurano via ambiente. Il valore predefinito resta un album. Il limite nativo Mornye e quello Lucida governano i trasferimenti per traccia. Il bridge, il broadcaster e la verifica browser Mornye sono condivisi, quindi i tentativi nativi usano una sola sezione di trasferimento. La validazione e la pubblicazione di un album possono proseguire mentre parte il trasferimento di un altro. I job Lucida usano staging e stato temporanei isolati, la stessa validazione FLAC e lo stesso publisher di Mornye. Il limite Amazon è condiviso tra i motori e i retry Lucida consultano le scadenze prima di ogni richiesta HTTP.

I test mirati coprono due job attivi, prenotazioni atomiche per registrazione e spazio, cancellazione e scadenza del provider rivalutata dopo l'attesa dello slot. Vedere BENCHMARKS.md per le misure sintetiche.

## Chiusura del blocco 6–8

Suite offline finale con Mornye 2.3.6 e profilo Utilities isolato, 214 Python e 8 JavaScript superati. Restano 12 avvisi FastAPI sulle API startup/shutdown. Build Docker del target locale e build incrementale completate. Smoke su HTTP e Chromium mobile emulato con SSE, polling e riapertura. Controlli fsguard e netguard superati. La fixture Lucida ha validato due FLAC sintetici e ritentato soltanto il brano mancante.

Su due album sintetici da dieci tracce la mediana è 218,98 ms con un job attivo e 171,99 ms con due. La pubblicazione di dieci FLAC con LRC su tmpfs ha mediana 10,054 ms. I risultati si riferiscono a fixture e container locali. Restano da verificare provider e trasporti effettivi, iOS Safari e PWA e Android su dispositivi fisici, ZimaOS/Navidrome e la riattivazione dello storage sulla topologia reale. Un mount con identificativo dispositivo/inode diverso resta sospeso anche quando il percorso è identico.

## Fase 9 · Download Liquid Glass

La schermata usa lo snapshot della coda per mostrare gli album in corso e l’elenco dei job. Il riordino agisce sulla priorità persistente dei soli job in coda. I pannelli mostrano le tracce, gli stati, i provider esposti dal motore, i progressi e le velocità quando disponibili. Il test mirato SQLite verifica la revisione e l’ordine dopo riapertura. Le prove browser end-to-end sono nella verifica finale del blocco.

## Fase 10 · Web Push

Il registro notifiche e l’outbox SQLite condividono la transazione di fine job. Le preferenze valgono per la sottoscrizione del dispositivo. Servono un’origine HTTPS privata, una chiave VAPID persistente e il permesso del browser. Il worker usa Web Push con payload cifrato, elimina le sottoscrizioni scadute e rispetta Retry-After. Le notifiche puntano al job e il service worker può aprire l’app a finestra chiusa. I test mirati coprono il riavvio del dispatcher, opt-in per categoria, origine, endpoint, deduplicazione e consegna simulata al service worker.

### Inizializzazione VAPID su AppData vuota

Con Web Push configurato, il primo avvio genera una chiave P-256 nel percorso persistente indicato da PROXI_VAPID_KEY_FILE. Il file viene scritto con permessi 0600 e pubblicato atomicamente senza sostituire una chiave esistente. Una chiave invalida lascia Web Push disattivato. Nel Compose ZimaOS il percorso predefinito è /data/vapid/private.pem, sotto il mount AppData esistente. I test Docker isolati verificano il primo avvio, un secondo processo sullo stesso volume, gli avvii concorrenti, il riuso della chiave esistente e il comportamento con configurazione assente o incompleta.

## Fase 11 · Artist Follow

Gli artisti seguiti e le uscite rilevate sono persistenti. Il worker riusa il catalogo Deezer e la cache dell’Artist Experience con intervallo di 15 minuti per artista e rispetta le sospensioni. Il primo controllo registra le uscite già visibili del giorno del follow. Le date precedenti sono escluse. Le nuove uscite compaiono nella Home e generano una notifica con link alla pubblicazione quando il dispositivo lo consente. I test mirati coprono baseline, intervallo, duplicati di ID o UPC e unfollow.

## Chiusura del blocco 9–11

Le Fasi 9–11 sono implementate e verificate nell’ambiente Docker locale. La suite offline con Mornye 2.3.6 e Utilities ha superato 219 test Python e 9 JavaScript. Restano 20 avvisi FastAPI sulle API startup/shutdown. Build incrementale proxi-library-phase11:verify da proxi-library-phase8:incremental, digest sha256:0a34a2192bbe2264723da10b6c7e7a8f602601179d2f02ab289294932b5581d2. Controlli fsguard e netguard superati.

Lo smoke Chromium desktop e mobile emulato su HTTPS locale ha verificato SSE, polling, riordino da tastiera, annullamento, Artist Follow, Home, link diretti e consegna push sintetica via DevTools senza schede dell’app aperte. Le fixture hanno verificato cifratura VAPID, deduplicazione, filtri di origine e rispetto di Retry-After. L’attivazione in produzione richiede la configurazione dell’origine HTTPS privata e della chiave VAPID persistente.

La correzione edge-to-edge mantiene il documento in flusso e ancora il dialog mobile alla viewport. La geometria ha superato il test emulato dopo aggiornamenti e animazioni. La regressione resta aperta fino alla prova obbligatoria su iPhone fisico con Dynamic Island, in Safari e nella PWA installata. Restano da verificare la consegna attraverso i servizi push reali e le PWA su dispositivi fisici.

## Regressione FLAC · Timeout di checkAvailability

Sul bridge effettivo Mornye 2.3.6, una fixture di metadati con HTTP 429 e Retry-After di 10700 secondi riproduce la perdita della risposta RPC quando la scrittura della scadenza fallisce con EACCES. Il listener aggiunto dal preload della Fase 5 rilanciava l’eccezione durante l’emissione dell’evento HTTP e impediva al callback nativo di completare la risposta. Il confronto con newEngine (2b2b5b6) e newEngine-ui prima della Fase 5 (d2481f4) conferma l’assenza del preload in entrambi i riferimenti. Lo stesso bridge, avviato senza preload per riprodurre quel percorso, consegna il 429.

La correzione in provider_limits.cjs lascia passare la risposta e registra un avviso privo di dati del provider. Conserva la scadenza in memoria quando la scrittura fallisce. Con AppData scrivibile, la scadenza resta persistente. Le fixture Docker con fsguard e netguard attive hanno verificato HTTP 200, HTTP 429 con persistenza e HTTP 429 con EACCES iniettato. In entrambi i casi di sospensione il retry rimane bloccato. I test delle guardie native hanno confermato il blocco di scritture esterne e connessioni loopback.

I test mirati Docker hanno superato 13 casi Python e 10 JavaScript. Il client HTTP Python nativo è stato verificato separatamente con trasporto simulato per 429 e 503. Verificati anche la serializzazione degli slot e il fallback FLAC della Fase 8. Il timeout riprodotto precede il trasferimento e si verifica invocando direttamente il bridge, quindi la riproduzione è indipendente dai lock della Fase 8. L’errore di scrittura osservato nella fixture è iniettato. Il trigger del timeout segnalato in produzione resta da confermare sui metadati Qobuz reali.

## Correzioni mirate · Atmos, destinazioni e Home

Il confronto con newEngine (2b2b5b6), 53bfda3 e d2481f4 ha confermato che la compatibilità d’edizione aggiunta al probe escludeva risposte dirette Atmos con metadati identificativi incompleti. Il probe accetta di nuovo i marker positivi diretti e le rappresentazioni stringa o lista nei campi Atmos, conservando i controlli sulle negazioni e sulle incompatibilità esplicite. Un album risolto con variante diversa lascia fuori dal probe i propri hint e campioni. Disponibilità negativa, risultato sconosciuto, timeout e sospensione hanno esiti distinti. La tracklist continua a precedere il probe e il risultato asincrono aggiorna badge, pulsante e tracce del pannello corrente. Risoluzione dell’edizione e validazione JOC/dec3 rimangono nel percorso di download.

La destinazione si sceglie in Impostazioni. Le richieste dei download usano la preferenza server e i job già registrati conservano l’assegnazione persistente. I volumi configurati, incluso proxy-disk quando presente, restano nell’indice e nella selezione automatica per spazio libero. Il carosello usa corrispondenze esatte con ID Deezer univoci e deduplica per ID. Le collaborazioni e la navigazione mantengono i flussi esistenti.

Il Compose ZimaOS mantiene main, mapping 6070:6067, port_map 6070, scheme HTTP e index /. Il rendering Compose passa e la route / restituisce la dashboard in fixture ASGI con origine HTTP locale e HTTPS Tailscale. L’errore mostrato dall’icona resta da verificare su ZimaOS confrontando l’URL aperto dal launcher con l’accesso diretto. La prova locale riguarda il routing del backend. La risorsa salvata dalla dashboard e l’eventuale blocco mixed content richiedono riscontro sul dispositivo.

Verifiche mirate con Mornye 2.3.6 e fixture Docker offline, 68 Python e 10 JavaScript superati. Inclusi i riferimenti Getting Older e Bad Boy, la copertura parziale FERITE, The Dark Side of the Moon, il rifiuto dell’attribuzione all’edizione LOCURA (Jam), badge asincrono in Chromium, destinazione persistente, JOC/dec3 e Retry-After. Controlli sintattici e git diff --check superati. La disponibilità dei cataloghi reali rimane da verificare.

## 19 dicembre 2026 · Motore, disponibilità e avanzamento

Fast-forward di newEngine-ui a 2a91c1e. Il Compose remoto risolve la registrazione secondo la verifica dell’utente su ZimaOS. Nessuna modifica locale al Compose.

Confronto con newEngine 2b2b5b6 e 53bfda3. Il percorso FLAC torna a una richiesta AsyncMornye con fallback nativo Hi-Res → Lossless per traccia. La conversione ALAC resta dopo il controllo del codec, per impedire la pubblicazione di sorgenti lossy convertite. Recupero separato per risultati mancanti o non validi, rispettando le sospensioni. FFprobe e decodifica sono paralleli entro il limite di validazione. Associazione, tag e pubblicazione atomica restano coordinati per lotto. Lo slot nativo resta esclusivo tra album per bridge, verifica browser e callback globali. Le tracce del lotto lavorano in parallelo e la validazione può sovrapporsi al lotto seguente.

Mornye 2.3.6 riusa lo stesso provider tra worker e sovrascrive il callback di avanzamento. Il broadcaster globale riproponeva anche voci di altri tentativi. Il collegamento temporaneo al provider lega il callback al task e alla singola invocazione, conservando il pool Node originale. I campioni vecchi vengono scartati prima di aggiornare i progressi. Totali stimati o contraddittori danno stato indeterminato. Velocità e tempo residuo derivano dai byte, il conteggio album dalle tracce trasferite o già presenti. Il 100% segue la pubblicazione. Polling e SSE leggono i progressi dalla stessa revisione SQLite. Ricontrollare il collegamento al provider a ogni aggiornamento Mornye.

Atmos mantiene la preview asincrona con cache separata. Il filtro dei risultati di ricerca escludeva anche candidati senza crediti prima della verifica tramite ID. Ripristinati i percorsi catalogo, ricerca album, prime tre tracce, risposta diretta e verifica dei candidati, con controllo dei conflitti di versione. Fixture sintetiche Happier Than Ever e Getting Older, badge e pulsante asincroni in Chromium, controllo negativo LOCURA (Jam). La risoluzione di edizione e la verifica JOC/dec3 rimangono nel download.

Web Push distingue il salvataggio HTTP 204 dalla consegna. Aggiunta prova mirata alla sottoscrizione corrente nelle Impostazioni, con intervallo minimo di 30 s. Log di accodamento, codice HTTP e tipo di errore senza endpoint né chiavi. Gestiti worker interrotto da eccezioni, cambio chiave VAPID e notifica finale dopo esito parziale. Verificati outbox, firma e payload cifrato decifrato con dispositivo simulato, Service Worker e link. La causa del mancato recapito specifico su iPhone non è confermata.

Rimosso lo spostamento residuo del body durante il ripristino artista. Gestiti focus, clipping e dimensione del viewport standalone WebKit. Verifica fisica obbligatoria su iPhone dopo caricamento, apertura tastiera, rotazione, ritorno dalla sospensione e aggiornamenti della coda, anche per la ricezione push in background.

### Misure locali offline

Docker proxi-library-phase11:verify, rete disabilitata, nessuna build. Mediane di cinque prove sintetiche con PROXI_TIMING=1. Richiesta simulata di 10 ms senza eventi, escluso il riscaldamento, 503,91 ms su newEngine e 16,18 ms sul codice aggiornato. Il relay precedente attendeva fino a 500 ms la chiusura del broadcaster. Risoluzione e disponibilità simulate con lettura JSON in memoria 0,032 e 0,042 ms, trasferimento simulato di 1 MiB su tmpfs 1,006 ms. Su silenzio ALAC di 120 ms, verifica e decodifica 292,951 ms, conversione FLAC 159,483 ms e pubblicazione locale 11,904 ms. Tempi di fasi diverse, non sommabili per stimare la durata reale. Restano da misurare cataloghi, rete, storage e velocità reali.

Verifiche mirate in Docker con Mornye 2.3.6. Superati 213 test Python nella selezione principale e due ulteriori casi distinti nei controlli successivi (motore nativo parallelo e decifratura Web Push), oltre a 10 test JavaScript. Ultimo controllo su 33 casi Python e 10 JavaScript superato. Passati anche controlli sintattici e git diff --check.

## 19 dicembre 2026 · Priorità Hi-Res e conferma Dolby Atmos

Il percorso introdotto in 82af8c8 accettava il risultato del fallback nativo per traccia e lo validava al livello Lossless. Proxi ora esegue un passaggio Hi-Res rigoroso sui provider compatibili e disponibili, seguito da un passaggio Lossless rigoroso per le sole tracce mancanti. Scadenze dei provider e Retry-After governano entrambi i passaggi. I log distinguono i risultati negativi dai controlli incompleti per errori o sospensioni. Nei dettagli del job compaiono profondità in bit e frequenza effettive del FLAC e l’eventuale downgrade. Una sorgente che ignora il tier richiesto può comunque causare un trasferimento scartato dal motore nativo.

Per Proxi-Mornye il pulsante Dolby Atmos rimane visibile nei tre stati rilevato, non verificato e probabilmente assente. La conferma spiega il rischio di fallimento e la possibile copertura parziale dell’album. Il percorso Atmos salva solo risultati con JOC verificato e conserva i controlli dec3 e di integrità. Le richieste Atmos simultanee riusano il probe in corso. Solo gli esiti conclusivi entrano nella relativa cache. I candidati generici senza identità vengono scartati. Remastered e Deluxe possono corrispondere dopo verifica, con Live, Jam e Remix incompatibili ancora esclusi.

Verifiche mirate in Docker locale con Mornye 2.3.6 e rete disabilitata. Superati 179 test Python e 11 JavaScript, inclusi avanzamento, Web Push, conferma Atmos, cache del probe, varianti, fallback selettivo e pubblicazione. Passati controllo sintattico JavaScript e git diff --check. Compose ZimaOS identico alla revisione di partenza. Cataloghi e trasferimenti reali restano da verificare.

## Atmos · Probe informativo e recupero album Amazon

Il confronto diretto con newEngine e 53bfda3 ha trovato due differenze. Il probe originale accettava i marker di catalogo e il matching album ripiegava sui titoli o sui nomi file. La revisione 1e40712 ha introdotto, nel percorso album, il matching rigoroso dei tag e la dipendenza dalle singole voci di successo del report Mornye. Un file presente poteva quindi essere escluso prima della verifica JOC. dd618dd ha inoltre mantenuto un filtro di identità nel probe informativo.

Il probe interroga le sorgenti disponibili e accetta i marker senza imporre l’identità della registrazione. Sospensione, timeout, errori temporanei e cache degli esiti conclusivi rimangono gestiti separatamente. La risoluzione e la pubblicazione verificano l’identità per conto proprio. Per gli album il matching usa l’ISRC, il titolo o il nome file in assenza di ambiguità, con controllo dei conflitti espliciti. Un ISRC diverso può essere accettato se titolo, artista, album e durata del file forniscono riscontri indipendenti. Il resolver Amazon può usare anche la corrispondenza dell’edizione e della tracklist completa, con posizione e durata. In un tentativo Amazon per l’album completo senza errori o salti si considerano anche i file locali senza una voce di successo individuale. Ogni file associato passa ancora per la verifica JOC, la finalizzazione dec3 e i controlli d’integrità.

Verifiche Docker offline con Mornye 2.3.6 e immagine esistente. Superati 160 test Python e 11 JavaScript. La fixture di Happier Than Ever usa 16 file simulati e completa il primo tentativo Amazon senza fallback, anche con tag parziali, ISRC di edizione diversi e quattro file assenti dal report individuale. La suite tecnica separata verifica JOC, dec3 e integrità. Verifica del catalogo reale su ZimaOS a cura dell’utente.

## Uso familiare · PWA, profilo locale e attribuzione

Riutilizzati manifest, Service Worker e Web Push con VAPID già presenti. Icone PNG da 192 e 512 px derivate dal logo, incluso un asset maskable da 512 px. Su origini sicure il Service Worker è registrato all’avvio. Il pulsante di installazione nelle Impostazioni compare quando il browser offre il prompt e scompare in modalità standalone o dopo l’installazione. L’accesso LAN HTTP resta disponibile. Per installazione e Web Push usare l’origine HTTPS privata Tailscale.

Il CSS critico copre layout e dock dal primo frame. La sequenza dello splash conserva i tempi esistenti, con un’immagine da 67 KiB per il logo al posto di quella da 649 KiB. Inter si carica in modo asincrono. Il timeout di sicurezza rimuove la copertura se l’avvio non parte. I browser che segnalano fino a 4 GB di memoria usano meno blur durante lo splash. L’onboarding parte al termine della dissolvenza, supporta il salto persistente e adatta il dialogo all’area visibile con la tastiera. Nome e deviceId appartengono all’origine e al profilo browser. Un cambio di nome mantiene l’identificativo. La destinazione e le altre preferenze globali continuano a essere condivise dal server.

La coda conserva nome e deviceId al momento della richiesta. La migrazione additiva SQLite conserva lo storico precedente e salva l’attribuzione anche dopo riavvii e retry. UI e notifiche mostrano il nome quando presente, con resa come testo. I duplicati conservano l’attribuzione della prima richiesta. Il deviceId non appare nelle risposte per coda e storico.

Verifiche fisiche residue. Su Android Chrome verificare prompt nativo, icona con maschere del launcher, tastiera, rotazione e fluidità su hardware meno potente. Su iPhone verificare avvio dalla schermata Home, safe area e tastiera del profilo. Su entrambe le piattaforme verificare consegna Web Push a web app chiusa e apertura del job da una notifica reale sull’origine Tailscale.

Verifiche finali in Docker locale senza rete con l’immagine esistente. Superati 100 test Python e 12 JavaScript. Chromium ha riportato zero errori di installabilità sulla fixture loopback. Provati CSS rallentato, recupero con JavaScript di avvio assente, profilo dopo lo splash, salto persistente, viewport mobile ridotta, flusso di sottoscrizione Push simulato e apertura del job su finestra esistente o nuova. Passati i controlli sintattici e git diff --check.

## Atmos · Riconciliazione per provider e ripresa del job

Confronto diretto con `newEngine`, `53bfda3` e `b421973`. I primi due raccoglievano i file dalla directory e dal report, cercavano la corrispondenza anche tramite titolo o nome file e potevano riprovare l’intero album in caso di errore. Il probe resta informativo. Il resolver Amazon aggiunto successivamente verifica l’edizione senza rendere obbligatorio il risultato del probe.

In Mornye 2.3.6 un URL album è una sola sorgente. Il LegacyDownloadAdapter espone il primo risultato strutturato della raccolta. In `b421973` un report con errori o skip disabilitava la scansione integrativa. I file esclusi non arrivavano al validatore e restavano fra i mancanti. Con 16 file, 12 successi e un errore simulato, Apple e Tidal ricevevano le tracce 13–16. In una seconda riproduzione su copia temporanea di `b421973`, il vero DownloadService con primo risultato skipped ha provocato richieste dell’intero album a entrambi. Queste prove dimostrano il difetto, senza identificare il report preciso della sessione ZimaOS.

- Ora l’orchestrazione riconcilia ogni tentativo isolato con una sola scansione se restano associazioni irrisolte. Verifica registrazione, formato, integrità e finalizzazione prima di pubblicare atomicamente il lotto. Solo i numeri ancora mancanti passano al provider successivo. Il log riepiloga callback osservati, risultati nativi, identificazioni, validazioni, pubblicazioni e motivi di esclusione.
- La coda ripristina le chiavi numeriche delle evidenze dopo SQLite. Il matching riusa l’ISRC alternativo verificato dal resolver solo sulle sorgenti native corrispondenti. Sono gestiti separatori dei file, titoli numerati e tag di posizione MP4 mancanti. Rimangono i controlli su ambiguità e versioni incompatibili.
- Per Atmos lo staging per job risiede in `DASHBOARD_DATA/.atmos-recovery`. Occorre spazio temporaneo in AppData. Un errore di pubblicazione I/O consente un secondo tentativo locale. Se persiste, il job conserva file e registro delle impronte per la ripubblicazione manuale dopo riavvio. La destinazione continua a usare le ricevute e il journal atomico del volume.
- Le sospensioni rilasciano gli slot. La coda usa le scadenze native e ricontrolla il blocco prima della ripresa, anche tra URL individuali. Un solo recupero automatico per provider e ciclo, poi pausa manuale. Senza scadenza certa non viene inventato un timer. Una sospensione non conferma indisponibilità Atmos. Il retry cambia generazione, ripulisce la telemetria delle tracce mancanti e respinge callback e snapshot obsoleti.
- Primo accesso con pagina bianca dedicata, titolo centrato a lettere progressive, campo dopo l’ultima lettera e rivelazione dello Store al salvataggio o allo skip. Riutilizzati splash, easing e blur, profilo e identificativo locali. Verifica fisica ancora necessaria per tastiera, safe area e fluidità iOS e Android.

### Verifiche offline e limiti

`tests/test_atmos_reconciliation.py` usa coda e SQLite reali, DownloadService e adattatore Amazon di Mornye 2.3.6 con risposte esterne simulate, file E-AC-3 5.1 sintetici e campi positivi JOC/ComplexityIndex simulati in MediaInfo. Matching, decodifica, hash dei pacchetti, finalizzazione dec3 e pubblicazione sono effettivi. I controlli negativi includono E-AC-3 ordinario, file corrotto e versione Live. Verificati 16/16 Amazon senza fallback, 14/16 con sole due richieste individuali ad Apple, sospensione di 300 secondi con ripresa Amazon e nuovo blocco, recupero della pubblicazione senza ritrasferimento. Controlli mirati anche su FLAC, concorrenza, SSE, riavvio, Web Push e Chromium mobile. Nessuna build o richiesta musicale reale.

Su ZimaOS verificare Happier Than Ever e Getting Older con le estensioni installate e un vero flusso JOC. Confrontare i riepiloghi per job, controllare le ricevute e verificare il countdown in caso di sospensione spontanea. Non è dimostrata la parità reale con newEngine.

Esito finale del blocco mirato Docker offline con le utility locali e immagine esistente: 234 test Python superati, 41 esclusi dal filtro, 20 avvisi e 14 test JavaScript superati. Controlli sintattici Python e JavaScript e git diff --check superati. Log locale in /tmp/proxi-combined2.log.

## Stabilizzazione Atmos e identità album · baseline cedbe71

L'utente ha verificato in produzione la pubblicazione di tutti gli 11 file Amazon trasferiti per Happier Than Ever. Restano da verificare la risoluzione e la disponibilità reale delle tracce 02, 07, 10, 13 e 15. Il confronto con newEngine 2b2b5b6 e 53bfda3 mostra la stessa richiesta Amazon nativa in qualità eac3 e una sostituzione preventiva dell'URL album aggiunta in newEngine-ui. Per gli album la richiesta Amazon torna a usare la sorgente di catalogo originale. Il matching, la scansione integrativa, i controlli JOC/dec3 e la pubblicazione per provider restano quelli della riconciliazione verificata. I riferimenti individuali di catalogo attraversano SQLite in un campo separato dalla preview pubblica e dai tag di pubblicazione.

Un provider sospeso viene saltato e il fallback considera le sorgenti successive. Il job conserva quanto pubblicato e riconcilia ogni lotto prima di calcolare le tracce ancora richieste. Una sospensione globale blocca il ciclo. Il job registra esiti per provider, traccia e generazione. Quando il report non permette di collegare un errore a una traccia, la traccia conserva causa sconosciuta. Il codice HTTP 428 VERIFY_REQUIRED è distinto da 404, 429 e timeout. La sospensione del gateway usa la scadenza assoluta quando disponibile. Le notifiche ritardate in Python riusano la scadenza acquisita dal trasporto o dal bridge. Il momento e l'origine del Retry-After Apple delle 00:00 UTC restano da accertare.

L'indice SQLite conserva i tag album canonici indipendentemente da volume e provider. Si riusa un riferimento pubblico della stessa edizione, oppure si confrontano artista album e struttura con barcode o data e intera sequenza di ISRC concordanti. L'associazione ambigua resta esclusa. Gli UUID MusicBrainz non verificati restano nella metadata di ricerca quando presenti. La finalizzazione li esclude dai tag canonici, che vengono applicati senza cambiare i riferimenti usati dal downloader, i crediti, gli ISRC o i numeri della registrazione. Il Navidrome disponibile in produzione e i tag originali SILK ROAD/PASSI restano da acquisire. Il valore predefinito del PID album usa MusicBrainz con ripiego su artista album, album e versione. Prima di 0.65.0 il ripiego includeva anche la data. Il valore effettivo è configurabile per libreria. [Documentazione Navidrome](https://www.navidrome.org/docs/usage/configuration/persistent-ids/)

### Verifiche locali

Suite completa nell'immagine locale `proxi-library-phase11:verify` con Mornye 2.3.6 e rete disabilitata. Superati 281 test Python e 14 JavaScript. L'unico fallimento, `test_artist_navigation_and_edge_to_edge_panels`, è stato riprodotto su una copia di `cedbe71`. Chromium osserva uno sfondo bianco al posto del grigio previsto all'avvio. Il test è rimasto nella suite. Passati anche tre test mirati successivi su errori misti e riparazione FLAC/M4A con rifiuto del rapporto obsoleto. Controlli sintattici e `git diff --check` superati.

La fixture Amazon usa Spotify all'ingresso del DownloadService nativo in eac3, pubblica 11 tracce e passa solo le cinque mancanti a Tidal con Apple sospesa per 50.212 secondi. Una sospensione globale con lo stesso intervallo impedisce tutte le richieste. Nei casi positivi la fixture Atmos simula JOC e ComplexityIndex, mentre associazione, pacchetti, decodifica, dec3 e pubblicazione sono effettivi. La fixture di riparazione misura i pacchetti E-AC-3 e verifica idempotenza e sidecar. Il raggruppamento effettivo in Navidrome non è stato eseguito perché manca un'istanza locale.

### Diagnostica successiva su ZimaOS

Dopo un rilascio autorizzato, impostare `PROXI_AMAZON_ATMOS_TRACE=1` e `PROXI_APPLE_ATMOS_TRACE=1` nell'ambiente del servizio per una singola verifica. La diagnosi della risoluzione ASIN nativa dettagliata usa una richiesta per traccia. Riprodurre il job album per il riepilogo di riconciliazione e, solo se necessario, selezionare singolarmente le tracce irrisolte in un tentativo autorizzato. Il bridge e Python riportano stato, provenienza e scadenza quando disponibili. Un limite osservato alla mezzanotte UTC da solo non identifica una quota giornaliera. Rimuovere le variabili al termine.

```bash
docker logs --since 30m proxi-library-mornye-ui 2>&1 |
  grep -E 'Amazon Atmos trace|Apple Atmos trace|Provider limit|\[proxi-limits\]|Atmos job='
docker exec navidrome navidrome --version
```

Per Navidrome, sostituire `navidrome` con il nome effettivo del container e controllare il PID album effettivo nella configurazione globale e della libreria.

### Riparazione assistita dei tag

La CLI confronta una sola cartella album indicizzata con le edizioni canoniche già registrate. Richiede un abbinamento univoco di album, posizione, titolo e ISRC. Il rapporto include file esclusi, certezza, edizione e differenze previste. Conservare il rapporto in `docs/private/`. Con storage disponibile e indicizzato, il dry-run si esegue così.

```bash
mkdir -p docs/private
docker exec proxi-library-mornye-ui python -m app.services.repair_album_tags \
  --album-dir '/music/Artists/Artista/SILK ROAD' > docs/private/album-repair.json
```

Dopo aver esaminato il rapporto, `--apply` richiede un'autorizzazione separata per la libreria reale. Il comando usa lo stesso rapporto anche per riprendere un intervento interrotto. Eseguire senza altri editor di tag attivi sulla cartella.

```bash
docker exec -i proxi-library-mornye-ui python -m app.services.repair_album_tags \
  --apply /dev/stdin < docs/private/album-repair.json
```

I file originali e il registro sono in `.proxi-album-repair/<id-rapporto>/` sul volume originale. L'applicazione confronta impronte, decodifica, hash del flusso e configurazione dec3 per E-AC-3 prima della sostituzione per file. Controlla copertine e tag della registrazione, lascia intatti i sidecar, aggiorna ricevute e indice. Le edizioni prive di evidenze sufficienti richiedono una verifica manuale prima di qualsiasi modifica.

## Amazon Atmos · baseline di produzione 41de4fb

Il test reale di Happier Than Ever su ZimaOS ha trasferito, riconciliato e pubblicato 10 tracce su 16. Getting Older (01) ha riportato una richiesta di verifica. Le tracce 02, 07, 10, 13 e 15 hanno riportato HTTP 404, le stesse della prova precedente. Il ripristino dell'URL album da solo non è bastato. La scadenza Apple osservata è rimasta 1797724800.083 e il blocco globale era assente.

`newEngine` a 2b2b5b6 e `53bfda3` usano `DownloadService.from_legacy_options` con Amazon `eac3`, fallback tra servizi disattivato, senza transcodifica o conversione AC-3. Mornye 2.3.6 passa comunque `allowFallback=true` alla RPC quando si usa l'override esplicito `eac3`. I due percorsi condividono questo comportamento della libreria. La pubblicazione Atmos richiede sempre E-AC-3 JOC e dec3 validi. La baseline 41de4fb conservava la richiesta nativa per gli album ma sostituiva ancora la sorgente di un brano individuale mediante un resolver Proxi. Inoltre copiava il provider JavaScript e sostituiva il callback durante il trasferimento. Il percorso Amazon ora lascia a Mornye risoluzione e trasferimento, da album e brano individuale, e osserva il broadcaster nativo come il ramo stabile. Il limite di concorrenza resta configurabile con valore predefinito 2. La coda conserva i riferimenti pubblici originali separatamente dalla preview e dai tag album canonici. La sospensione autentica continua a governare i retry e la riconciliazione resta nel percorso moderno.

Mornye 2.3.6 espone il primo esito di un album al servizio che chiama il downloader legacy. Il worker sottostante emette invece esiti per traccia, che ora alimentano `atmos_attempts` per Amazon. L'associazione usa il riferimento della registrazione e, quando questo manca, il riscontro univoco dei metadati. I file effettivamente associati completano il dato sul trasferimento. La baseline confrontava numeri interi con chiavi di progresso testuali, perciò riportava `transferred=false` anche per trasferimenti segnalati. Una richiesta di verifica individuale resta legata alla propria traccia. La pausa provider segue la sospensione effettiva del gateway o del runtime. Una pausa Apple remota dal tentativo Amazon non diventa il timer bloccante quando Amazon resta utilizzabile.

Il branch stabile lasciava Mornye senza pin, usava Node dal sistema e apriva un client ausiliario che registrava il registry e inizializzava il client HTTP condiviso. La versione storica installata su ZimaOS e le versioni storiche delle estensioni non sono documentate. L'attuale runtime conserva Mornye 2.3.6, Node 22 nel Dockerfile e i guard attivi. Il manifest del container locale riporta Amazon 2.3.21. La fixture usa Mornye 2.3.6 per entrambe le versioni Proxi e sostituisce le risposte esterne al confine RPC. In quel confronto gli input Amazon coincidono, compresi ISRC, metadati Spotify, ASIN risolti nativamente e opzioni di trasferimento. La causa produttiva delle cinque risposte HTTP 404 resta indeterminata. Un HTTP 404 da solo non conferma l'assenza dell'Atmos.

L'HTML richiede la rivalidazione, i riferimenti JavaScript sono `app.js?v=50` e `device-profile.js?v=3`. La registrazione del service worker richiede la rivalidazione senza cache per il codice del worker. Web Push continua a usare lo stesso URL e lo stesso scope.

### Verifiche offline

Suite completa con Docker esistente `proxi-library-phase11:verify` e rete disabilitata. Superati 283 test Python e 15 JavaScript. L'unico fallimento, `test_artist_navigation_and_edge_to_edge_panels`, è intermittente e riprodotto anche sulla baseline 41de4fb con lo stesso sfondo bianco al posto del grigio previsto. Controlli sintattici e `git diff --check` superati.

Il test comparativo attraversa il vero Mornye fino a `checkAvailability` e `download`. Con le risposte RPC sintetiche del caso 10+6, identifica i cinque 404 e la verifica di Getting Older, pubblica i dieci trasferimenti, conserva l'identità album e ritenta soltanto le sei tracce mancanti. La fixture conferma l'equivalenza con il percorso stabile anche per un ISRC Atmos diverso confermato dal riscontro di catalogo simulato. Il segnale positivo JOC è simulato. Pacchetti audio, finalizzazione dec3 e pubblicazione vengono controllati sui file effettivi della fixture.

### Aggiornamento e verifica autorizzata su ZimaOS

Dalla directory che contiene la configurazione Compose già installata, attendere il completamento di Publish Proxi Library image, poi eseguire:

```bash
docker compose -f compose.zimaos.yaml pull proxi-library-mornye-ui &&
docker compose -f compose.zimaos.yaml up -d --no-deps proxi-library-mornye-ui
docker image inspect ghcr.io/sx273/proxi-library:newengine-ui \
  --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}'
```

Per una riproduzione autorizzata, impostare `PROXI_AMAZON_ATMOS_TRACE=1` nell'ambiente del servizio. La traccia album riporta riferimenti pubblici, ASIN proposto da Mornye, ASIN passato al trasferimento, ISRC, posizione, opzioni e versione del manifest. Per una singola traccia include anche le sostituzioni ASIN emesse dall'estensione quando correlabili. Raccogliere gli stessi campi su entrambe le versioni prima di confrontare le risposte. Usare lo stesso mercato, la stessa estensione e lo stesso profilo autorizzato nel confronto reale. Rimuovere la variabile dopo la verifica.

```bash
docker exec proxi-library-mornye-ui node --version
docker logs --since 30m proxi-library-mornye-ui 2>&1 |
  grep -E 'Amazon Atmos trace|Atmos job=.*ext:amazon|Atmos job=.*pausa_provider'
curl -fsS http://127.0.0.1:6070/ | grep 'app.js?v=50'
curl -fsSI http://127.0.0.1:6070/service-worker.js | grep -i cache-control
```

## Completamento Atmos e sospensioni · baseline b0b1378

I timer di Python e del bridge persistono una scadenza assoluta. Una risposta HTTP appena ricevuta può fissare una nuova scadenza. I report, incluse le eccezioni con header, riusano il limite già osservato quando corrisponde. Il confronto tra ambiti tollera 120 secondi e conserva la scadenza più lontana senza estendere il blocco a servizi estranei. Il cap di 24 ore vale solo per valori estratti dal testo. Il countdown mostra valore dichiarato quando disponibile, scadenza UTC e causa. La coda può riprendere alla scadenza conosciuta anche se il diagnostico delle sessioni non è disponibile.

Amazon usa sorgenti e broadcaster nativi. Per un album parziale Apple può richiedere l'intero album in un unico tentativo. La riconciliazione considera solo le tracce ancora mancanti. Il journal precede la pubblicazione e le ricevute dei file pubblicati evitano duplicati al riavvio. La sospensione temporizzata di Apple dopo un parziale conserva i file e rimanda la ripresa alla sua scadenza. Alla ripresa Amazon riceve prima le sole tracce mancanti. Il ciclo termina appena `pending` è vuoto. TIDAL entra soltanto come ultimo fallback quando restano tracce da pubblicare. Un 404 o una verifica individuale resta un esito della traccia.

Apple usa nuovamente sessioni firmate e la ricerca del percorso 53bfda3. La richiesta Atmos conserva le opzioni native di concorrenza e retry. Una corrispondenza univoca di ISRC e titolo permette di tollerare differenze di attribuzione. Live, remix, conflitti di edizione identificabili e file privi del JOC richiesto restano esclusi. Un errore locale su un file Amazon lascia spazio al fallback per le mancanti, mentre gli errori sistemici interrompono il ciclo. Il dispatcher riprende dopo un'eccezione e libera lo slot anche se l'ultimo salvataggio fallisce. Amazon o Apple assenti producono un esito esplicito.

La procedura precedente di pull e ricreazione usa il volume esistente. Per verificare l'asset usare `curl -fsS http://127.0.0.1:6070/ | grep 'app.js?v=51'`. Il timer Apple ancora attivo continua dalla scadenza registrata sul volume. La prova reale del catalogo Amazon resta aperta.

Verifica finale nell'immagine Docker esistente, con rete disabilitata. Superati tutti i 285 test Python e 15 JavaScript. Le fixture coprono 16/16 da Amazon, completamento Amazon+Apple senza TIDAL, TIDAL con sole tracce mancanti, ripresa Apple con diagnostica sessioni indisponibile, replay del timer dopo riavvio e validazione JOC. Nessun fallimento nella suite finale.

## Logo artista e dissolvenza delle copertine

La pagina artista conserva l’hero mobile a 62svh con nome o logo centrati e il pulsante Segui sotto. Il logo viene caricato in modo asincrono dopo la discografia. La ricerca iTunes nello storefront IT verifica il nome e le pubblicazioni in comune con Deezer. Per gli omonimi servono più riscontri e un solo candidato confermato. I PNG trasparenti convalidati sono serviti dal backend e salvati in `artist-logos.sqlite3` in AppData per 28 giorni. L’assenza conclusiva dura 3 giorni. HTTP 429 sospende soltanto questo servizio e conserva la scadenza anche al riavvio.

Lo sheet conserva la copertina grande. La dissolvenza è applicata anche all’interno dell’immagine quadrata e lo sfondo sfocato estende i suoi colori nel resto dello sheet. Nella pagina artista la foto sfuma dal 58% dell’hero. I contratti di download e notifica restano quelli della baseline.

Verifica Docker isolata sulla baseline di lavoro `8dd2cca` con 297 test Python e 15 Node superati. Playwright ha verificato e acquisito schermate a 402×874 con inset superiore simulato di 59 px e a 1440×900. La risoluzione e la disponibilità dei loghi Apple sono state verificate con fixture.

## Coda, sospensioni Atmos e loghi · baseline 98a23c1

Le chiavi di richiesta vengono ripulite in SQLite al termine dei job e all'avvio per le righe orfane. I conflitti conservano le prenotazioni dei job visibili attivi e l'evidenza dei file pubblicati verificata con l'impronta. Atmos usa Amazon e Apple nello stesso ordine per probe, trasferimenti e sospensioni. Una scadenza nota può accodare fino a tre riprese automatiche, mantenendo i file pubblicati e il recupero locale.

Verifica offline in Docker isolato con 299 test Python e 15 Node superati. Le fixture coprono la riapertura di SQLite, la deduplica attiva, la ripresa 10+6 con Apple sospesa, il tetto di tre riprese e l'esclusione di TIDAL da Atmos. I trasferimenti reali dei provider e la resa su iPhone fisico restano da verificare.

## Diagnosi conflitti coda · baseline ad75030

La preview e la conferma consultano l'evidenza SQLite delle pubblicazioni quando l'indice della libreria non conferma ancora il file. Il controllo usa la stessa identità di registrazione e la stessa impronta del conflitto. I file fuori dalle radici verificate o nelle directory escluse dall'indice non bloccano una nuova richiesta. Un retry che dichiara un sottoinsieme prenota solo i numeri selezionati.

I 409 strutturati e i log riportano ramo, job, stato, visibilità, numero e titolo. Il percorso di pubblicazione è relativo alla libreria. Lo sheet aggiorna tick e selezione se una traccia viene pubblicata tra la preview e la conferma.

Suite isolata superata con 303 test Python e 15 Node. La fixture HTTP verifica le tre mancanti dopo la rimozione, il dettaglio delle due classi di conflitto e l'aggiornamento dell'ownership mentre l'indice è ancora in ritardo.

## Associazione dei file Atmos · baseline 907a7dd

L'associazione usa il titolo al netto dei featuring e accetta crediti estesi dell'artista principale. Un ISRC diverso richiede conferme indipendenti da titolo, artista, posizione e durata. Un file non associato produce un riepilogo di tag e candidati pendenti. Dopo aver pubblicato i file validati, il ciclo prova individualmente le tracce irrisolte con riferimenti univoci presso lo stesso provider. Si ferma quando la selezione è completa e continua a rispettare le sospensioni. I controlli JOC e dec3 restano quelli della pipeline Atmos.

Suite completa Docker isolata con 307 test Python e 15 Node superati. Il controllo mirato finale ha superato 147 test Python, inclusi lo stop dopo il recupero individuale e il rifiuto di crediti, posizione o durata incompatibili. Le fixture simulano le risposte dei provider.

## Diagnosi consegna Apple Atmos e alias thasup · baseline 96e92ec

La diagnostica `Atmos delivery` riporta riferimenti pubblici, modalità album o traccia, evidenze audio dichiarate e codici classificati. L'assenza del marker resta distinta da una risposta esplicita sullo stream. Dopo un fallimento album, il tentativo individuale Apple può verificare posizione e identità nell'album nativo e cercare l'ISRC esatto. Le fixture confrontano tracce consegnate e mancanti. La causa produttiva della mancata consegna di FASHION resta da confermare.

La finalizzazione normalizza tha Supreme in thasup nei crediti scritti. Per una libreria esistente la CLI produce prima un rapporto, poi applica soltanto il rapporto approvato. Mantiene percorso, sidecar e pacchetti audio, con backup sul volume e riconciliazione dell'indice.

```sh
python -m app.services.repair_album_tags --artist-aliases-dir /music > /tmp/thasup-report.json
python -m app.services.repair_album_tags --apply /tmp/thasup-report.json
```

Suite completa Docker isolata con 312 test Python e 15 Node superati. Dopo gli ultimi ritocchi sono passati anche i gruppi mirati Apple, Amazon, FLAC e riparazione alias. La riparazione è stata applicata soltanto a fixture FLAC e M4A.

## Tipo entità e storefront Apple Music · baseline 23713ad

La risoluzione Apple richiede un tipo entità coerente con il riferimento pubblico o verificato dal catalogo. Il primo tentativo conserva lo storefront risolto. Dopo una mancata disponibilità a catalogo, il riferimento pubblico può essere ritentato una volta nell'altro storefront tra Italia e Stati Uniti con lo stesso ID. Quando la ricerca traccia si esaurisce, una riga univoca per titolo, disco e posizione nell'album nativo può fornire il riferimento `?i=`, anche con durata diversa o marker Atmos assente. I log riportano ID pubblico, tipo e storefront. La pipeline Atmos continua a controllare JOC dopo il trasferimento. FLAC può riprovare presso Apple allo stesso livello qualitativo dopo un errore di associazione del catalogo, prima di passare a Lossless.

Verifica Docker isolata con 317 test Python e 15 Node superati. I test mirati coprono l'ID artista spurio, la durata divergente, il mantenimento del primo storefront, un solo cambio US↔IT e il recupero FLAC allo stesso tier.

## Ricerca Apple Music per album nel catalogo IT · baseline a6d164a

Per una traccia ancora mancante dopo i percorsi esistenti, Atmos e FLAC possono cercare l'album nel catalogo IT. Occorre un solo album con titolo e artista corrispondenti e una sola traccia nativa con titolo, disco e posizione corrispondenti. L'URL Apple conserva lo storefront IT. La durata e l'assenza del marker Atmos non scartano l'associazione. La verifica JOC resta a valle del trasferimento.

La fixture FASHION risolve l'album `1694363174` e la traccia `1694363425`. I test controllano anche che il catalogo IT resti inutilizzato quando i percorsi esistenti portano a un trasferimento riuscito e che il job riusi la stessa ricerca per più tracce dello stesso album. I log indicano origine, ID pubblico, tipo, storefront e stadio di ricerca senza riferimenti di sessione. La consegna reale su ZimaOS resta da verificare.

Verifica Docker isolata con 325 test Python e 15 Node superati.

## Chiusure, onda Home e documentazione · baseline 153d56b

Il passaggio indietro dalla pagina artista ripristina subito schermata e scroll. La superficie in uscita è una copia visiva temporanea e non interattiva che si dissolve sopra la destinazione. La chiusura dell'artista e quella dello sheet durano 420 ms, con blur fino a 8 px. La riduzione del movimento conserva le chiusure immediate.

L'onda Home conserva le pose ai quarti di ciclo e usa un'interpolazione periodica lineare sui fotogrammi campionati. Il ciclo dura 12,8 secondi e il riflesso mantiene lo sfasamento di un quarto. Rimangono la pausa fuori dalla Home e la disattivazione con movimento ridotto.

README e guida passo passo sono in inglese. La galleria usa le immagini ripulite, con marchio trasparente per i temi chiaro e scuro. La guida chiarisce quando una richiesta Dolby Atmos può restare parziale anche se lo stesso brano è disponibile in FLAC.

Le fixture Chromium verificano su viewport iPhone la destinazione visibile sotto la chiusura, il ripristino dello scroll, la navigazione avanti durante l'uscita e la pausa dell'onda fuori dalla Home. Per la resa su Safari serve una prova sul dispositivo.

## Identità persistente dei volumi · baseline cfed7bb

La migrazione verifica ID, percorso e inode della radice, oltre al marker quando richiesto o presente. Per `/music` è obbligatorio il mountpoint e resta possibile usare l'inode legacy senza marker. L'app non crea marker. Un marker esterno con il valore atteso viene acquisito e poi richiesto nelle verifiche successive.

Il registro aggiorna nella stessa transazione l'identità stabile aggiuntiva e lo stamp `[st_dev, inode]` compatibile con il rollback. La coda conserva la forma legacy e registra l'identità stabile quando valida il job. Le guardie durante scritture e pubblicazioni usano il fingerprint runtime. Le prenotazioni si aggregano per filesystem corrente. L'indice conserva ownership e metadati e riallinea il device per i file della radice verificata, comprese le radici Navidrome e annidate. Il manifest Atmos confronta percorso relativo e inode, dimensione e mtime del file validato. Le ricevute di pubblicazione sul volume usavano già questi dati. I rapporti di repair nuovi registrano anche l'impronta del file e continuano a verificare SHA-256. I rapporti legacy usano hash e impronta indicizzata come evidenza disponibile.

La prova di rollback in Docker ha riaperto database e indice migrati con il codice di `cfed7bb`, validato entrambi i volumi e il job in coda, ed eseguito la scansione con il formato originale senza rileggere i metadati. I cambi di device sono simulati con inode reali di fixture. La topologia ZimaOS e la libreria reale non sono state usate.

Verifiche in Docker locale con rete disabilitata e Mornye 2.3.6. Superati 88 test Python mirati, 392 test Python nella suite completa e 16 test JavaScript. Le fixture coprono anche la migrazione concorrente, gli stamp malformati e la comparsa di un marker esterno prima del commit.

## Mornye browser verification · baseline `086b6d5`

Mornye 2.3.6 resets its shared logger to WARNING whenever it creates a client. The Utilities solver emits its Chromium profile event at INFO. Proxi enables INFO on the solver and signed-session emitters and filters sensitive fields at the source. It recognizes the current and legacy event formats. The native attempt follows the signed-fetch callback across the Node bridge reader and the solver thread. The Utilities callback is part of the internal solve flow and offers no host subscription to browser launch. The logged profile and the mapped X11 window provide the launch and readiness signals.

The existing dialog uses the window of the active attempt after the loopback VNC server responds with RFB. The dashboard checks session status while a native download is active because browser readiness can change without a queue revision. The dialog remains accessible during device-profile onboarding. An offline fixture clicked a local checkbox through noVNC and observed the dialog and connection close on success. Live Turnstile behavior on ZimaOS still requires a controlled user test.

The 2.4.7 audit found a quality fallback incompatibility. With the same offline provider fixture, the 2.4.7 native engine remembers a definitive Hi-Res failure across quality tiers and skips the expected Lossless call. The candidate also consults the extension's quality summary for an early Hi-Res rejection when the raw catalogue listing is absent. Proxi retains 2.3.6 and the Playwright Chromium runtime. CloakBrowser, GLX configuration and runtime size or memory differences remain outside the verified build.

The existing local image passed 107 targeted Python tests and all 397 Python tests. The amd64 rebuild from the repository Dockerfile passed the 23 virtual-browser tests, 16 JavaScript tests and the offline entrypoint and HTTP smoke test. Its first full run passed 396 of 397 tests. The artist-collection artwork request-count failure reproduced on the unchanged baseline rebuilt with the same dependencies, including Playwright Chromium 1260.

## Mornye download diagnostics · baseline `fef5aeb`

Solver-launch and legacy manual-verification notices stay in the filtered logging path. They create no download verification request or viewer. Session status exposes desktop VNC only for explicit Lucida preparation. The separate browser diagnostic retains its own request token. The frontend also ignores download browser fields from stale responses.

FLAC stops the provider and quality ladder when the current provider and another configured provider share a manifest namespace and gateway with an active signed-session deadline. The queue retains the deadline and waits for a manual retry after expiry. Results already delivered by that attempt still go through normal validation and publication. A shared pause writes no Hi-Res quality ceiling. The ordinary Hi-Res to Lossless fallback remains covered by the provider-order tests.

The installed test fixture uses Mornye 2.3.6 and Utilities 1.1.9. The public signed-session API exposes status, clearing and pruning. Mobile Utilities can bootstrap and exchange an existing verification result, while `ensure_session()` expects an authenticated session. The signed-fetch implementation does not invoke its declared manual callbacks. This version offers no supported standalone browser validation with completion and persistence for the dashboard. The manual validation action and its live acceptance test remain pending.

Offline Docker verification passed 106 targeted Python tests, a complete 397-test Python rerun, 16 JavaScript tests and the entrypoint HTTP smoke test. The first run's artist refresh timeout at `test_artist_navigation.py:330` also occurred on `fef5aeb` with the same local runtime. The verification fixture exercises the real logging bridge and an X11 window without making provider requests.

## Mobile callback feasibility · baseline `61bdde9`

The Utilities 1.1.9 mobile URL builder includes a loopback callback parameter but replaces a caller-supplied state with the namespace. Its docstring describes a redirect, while the authentication implementation documents that the mobile challenge page completed verification without navigating to that callback. The desktop callback belongs to the separate community session flow and cannot establish the mobile contract.

With the real Utilities client and an offline mock gateway, direct bootstrap persisted a session without opening a browser. The browser test persisted a session when the fixture deliberately delivered the callback. A fixture page that completed without navigating left the listener waiting and never reached the exchange. Wrong state, missing callback data and failed exchange also left the session unauthenticated. Native backoff reads both its local and server deadlines. The local clear operation preserved the server deadline in the fixture.

The public FLAC bundle manifests share one backoff group across Qobuz, Apple Music, TIDAL and Deezer. Utilities keys its session files by namespace, gateway, app version and platform. Those manifests yield four separate session records, so successful validation of one would prove nothing about the others.

The feasibility gate remains blocked at callback delivery and one-time state. The audit stopped before adding an adapter, viewer or validation action. No live gateway test was performed. Offline verification passed eight audit cases, 106 targeted baseline Python tests, 16 JavaScript tests and the entrypoint HTTP smoke test.

## Explicit Mornye session validation · baseline `dede604`

Settings now offers a user-initiated validation for the installed FLAC providers. The app builds native Utilities clients from their manifests and deduplicates only identical session file keys. The four reference provider manifests share a cooldown but have separate session records. Each record is checked locally and can complete immediately when already authenticated or when bootstrap obtains a session directly.

For a challenge, the app opens a temporary window with the existing Playwright Chromium and attaches the loopback VNC server to that window. The user completes the page personally. A one-time loopback callback path binds the callback to the current record in addition to the namespace state supplied by Utilities. The masked manual-entry field remains available while the viewer is open. The first valid submission wins. Each record has a four-minute limit, and browser, callback listener and VNC close before exchange or on teardown.

The adapter holds the native transfer slot and Utilities namespace lock during validation. An active deadline prevents bootstrap. Native failure accounting honors server deadlines, and a successful exchange is verified by reloading the session file before clearing the expired local schedule. The first failure stops the sequence and retains the prior outcomes. An affected paused job can be retried manually when its required records are valid and its other limits permit it. The download-time verification path still creates no viewer.

The offline Docker checks passed 119 targeted Python tests, 17 JavaScript tests and the HTTP smoke test. They cover direct bootstrap, callback and pasted input, persistence, the shared deadline, noVNC/RFB, independent viewers, stale requests, and FLAC fallback and pause regressions. Callback delivery and the manual grant display on the real gateway remain to be verified in the single user-controlled trial.
