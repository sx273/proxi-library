# Benchmark locali

`scripts/phase1/run` usa l’immagine Docker locale già disponibile. Crea un container temporaneo per ogni variante con rete esterna disabilitata, `/data` e `/music` su tmpfs e solo il codice necessario montato in lettura. `newEngine` viene esportato dal commit `2b2b5b6`. Per `newEngine-ui` il default è la copia di lavoro. Impostare `PROXI_PHASE1_BASELINE=1` per esportare invece `d2481f4`. La Web UI nativa usa il comando Mornye della stessa immagine. Le estensioni locali non sono richieste per i benchmark.

```bash
scripts/phase1/run smoke
scripts/phase1/run benchmark
scripts/phase1/run fixture
scripts/phase1/run guards
scripts/phase1/run test
PROXI_PHASE1_BASELINE=1 scripts/phase1/run test
PROXI_PHASE1_UTILITIES=1 PROXI_TIMING=1 scripts/phase1/run test
```

Per la suite Python il runner copia i pacchetti di test puri dal Python host nel mount temporaneo. Per replicare la prova usare pytest 9.0.2 con `pluggy`, `iniconfig`, `packaging` e `pygments`. Il profilo Utilities facoltativo copia soltanto sorgenti Python e manifest dal container fermo.

## Misure iniziali

Tempi in millisecondi, ottenuti in Docker locale su un singolo host. Per ogni scenario sono state misurate 30 richieste a caldo per variante e registrata separatamente la prima risposta. Nel primo scenario NewEngine-UI include la strumentazione della Fase 1.

| Scenario | Variante | Prima | Mediana | p95 |
|---|---|---:|---:|---:|
| GET della pagina HTML via loopback | newEngine | 39,53 | 2,700 | 3,723 |
| GET della pagina HTML via loopback | newEngine-ui | 34,07 | 2,629 | 3,243 |
| GET della pagina HTML via loopback | Mornye Web UI | 57,77 | 6,976 | 10,975 |
| Fixture 10 tracce, preview Proxi | newEngine | 14,828 | 12,950 | 14,253 |
| Fixture 10 tracce, preview Proxi | newEngine-ui | 17,324 | 17,374 | 20,256 |
| Fixture 10 tracce, MetadataService nativo | Mornye-Python | 10,385 | 10,341 | 10,445 |

La prima risposta HTTP include il riscaldamento della route. Il tempo dall’avvio del processo alla prima risposta è stato rispettivamente 2165, 1926 e 3176 ms con controlli a intervalli di 100 ms. La risposta nativa conteneva 227643 byte, contro 18275 e 20207 byte per Proxi. Questa misura riguarda la consegna dell’HTML e serve da verifica iniziale dello stack.

La fixture restituisce le stesse dieci tracce con latenza simulata di 10 ms e una sola richiesta simulata per prova. Sostituisce il probe Atmos. Il percorso nativo misura MetadataService, mentre Proxi misura la propria preview con il client sostituito. Le misure coprono operazioni diverse. Nessuna delle due prove include rendering, provider reali, trasferimenti audio, speed, validazione e pubblicazione end-to-end. Nessuna variazione prestazionale sul download può essere dedotta da questi valori.

## Estensione delle misure

- Preparazione e rendering della tracklist, prima risposta e cache calda. Registrare provider, versione, qualità, scelta del client, richieste effettive e CPU/memoria.
- Per l’audio simulare singola traccia, album, Hi-Res, Atmos, selezione parziale, provider sospeso e fallback. Registrare conferma, risoluzione, primo byte, ultimo byte, velocità, validazione, finalizzazione, pubblicazione e completamento. Misurare separatamente fasi sovrapposte e percorso complessivo.
- `PROXI_TIMING=1` misura gli intervalli applicativi con log privi di metadati dei brani. Il tentativo Mornye misura l’intera chiamata, inclusi risoluzione, retry e trasferimento. Per separare i tempi di rete servono eventi o contatori del motore. Prima di ogni prova reale verificare Retry-After anche nei retry interni.
- Verificare tempi percepiti e fluidità Liquid Glass su iOS, Android e desktop. I risultati Docker qui sopra non misurano il comportamento delle PWA sui dispositivi.

## Fase 2 · Pubblicazione FLAC e LRC

`PROXI_PHASE1_BASELINE=1 scripts/phase1/run publication` misura il publisher di `d2481f4`. `PROXI_PHASE1_IMAGE=proxi-library-phase2:verify scripts/phase1/run publication` misura il publisher con journal e ricevute. Stessa immagine di base Mornye 2.3.6, dieci FLAC sintetici con LRC, 30 iterazioni su destinazioni nuove in tmpfs dopo la prima prova.

| Publisher | Prima iterazione | Mediana | p95 |
|---|---:|---:|---:|
| Prima del journal | 3,085 ms | 2,381 ms | 3,415 ms |
| Fase 2 con journal e ricevute | 12,202 ms | 5,267 ms | 9,525 ms |

La differenza include risoluzione dei conflitti, staging e scrittura del journal. La prova misura soltanto la pubblicazione su tmpfs. I costi di sincronizzazione su disco fisico possono essere diversi. Il test di fallback verifica separatamente che cinque tracce già associate non vengano richieste di nuovo nel caso misto e che dieci tracce già associate evitino del tutto il secondo tentativo.

## Fasi 3–5 · Confronto sintetico offline

Immagine incrementale `proxi-library-phase5:verify` da `proxi-library-local:newengine-ui`, Mornye 2.3.6. Ogni misura riporta 30 campioni dopo il primo, in ms. Le esecuzioni possono risentire del carico della macchina, inclusa la suite Docker.

| Operazione | Ambiente | Mediana | p95 |
|---|---|---:|---:|
| Tracklist con probe supplementare di 100 ms | d2481f4 | 114,527 | 116,659 |
| Tracklist con probe differito di 100 ms | Fase 5 | 13,622 | 14,521 |
| Preview sintetica ordinaria | newEngine | 11,662 | 12,541 |
| Preview sintetica ordinaria | newEngine-ui Fase 5 | 14,277 | 15,506 |
| MetadataService nativo | Mornye-Python | 10,240 | 10,328 |
| Pubblicazione 10 FLAC con LRC su tmpfs | Fase 5 | 5,934 | 6,950 |
| GET HTML loopback | newEngine | 1,904 | 2,403 |
| GET HTML loopback | newEngine-ui Fase 5 | 2,277 | 3,076 |
| GET HTML loopback | Mornye Web UI | 7,909 | 14,219 |

La prova differita simula una risposta di dieci tracce in 10 ms e un probe separato di 100 ms. Ogni variante riceve 31 risposte simulate della tracklist. Il timer si ferma al ritorno di preview_mornye, prima del probe differito. Il lavoro supplementare continua successivamente. Questa prova misura la dipendenza dalla latenza del probe. Il test Playwright controlla separatamente che il pannello sia utilizzabile durante l’attesa. La preview ordinaria conserva un costo superiore al vecchio branch. MetadataService misura solo la parte nativa. Il benchmark di pubblicazione della Fase 2 aveva mediana 5,267 ms e p95 9,525 ms. Non sono stati misurati banda, tempo al primo byte o velocità di download dai provider reali.

```bash
export PROXI_PHASE1_IMAGE=proxi-library-phase5:verify
PROXI_PHASE1_BASELINE=1 scripts/phase1/run deferred
scripts/phase1/run deferred
scripts/phase1/run fixture
scripts/phase1/run publication
scripts/phase1/run benchmark
scripts/phase1/run guards
PROXI_PHASE1_UTILITIES=1 PROXI_TIMING=1 scripts/phase1/run test --tb=short
```

## Fasi 6–8 · Scheduling e pubblicazione offline

Target Docker locale con Mornye 2.3.6 e volumi tmpfs. La prova della coda esegue due album da dieci tracce per iterazione, dodici iterazioni per configurazione. Il trasferimento simulato dura 55 ms per album e occupa un unico slot Amazon. La validazione simulata dura 45 ms. La misura include prenotazione SQLite, lavoro del dispatcher e persistenza dello stato terminale.

| Operazione | Mediana | p95 |
|---|---:|---:|
| Due album con un job attivo | 218,98 ms | 223,74 ms |
| Due album con due job attivi | 171,99 ms | 173,73 ms |
| Pubblicazione di 10 FLAC con LRC su tmpfs, 30 iterazioni | 10,054 ms | 10,763 ms |

La configurazione a due job ha ridotto la mediana del carico simulato del 21%. Il benchmark misura la sovrapposizione di trasferimento e validazione. Non fornisce misure di banda, latenza dei provider, consumo su ZimaOS o prestazioni del disco fisico. Il predefinito resta un album attivo.
