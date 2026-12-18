# Casi di regressione

Per la prima riproduzione impiegare fixture sintetiche e report simulati. I test storici non provano lo stato corrente dei provider.

| Caso | Accettazione |
|---|---|
| Bad Boy, Spotify `2RtHstoMxzCZp3QaR5unjR`, Amazon `B0D968D6LQ` | La sorgente verificata sopravvive da preview a pubblicazione; controllare JOC/dec3. |
| Getting Older, Spotify `4HOryCnbme0zBnF8LWij3f` | Coprire ASIN storico `B093JBJWDW` e fixture `B093JDNKFD` senza presumere che identifichino la stessa entità. |
| LOCURA (Jam), sette tracce | Atmos della registrazione originale non conferma Jam. Conservare separatamente 404 Amazon e qualità mancante Apple. |
| FERITE Deluxe | Separare standard, deluxe e copertura parziale. |
| The Dark Side of the Moon | Contare separatamente trasferimento, associazione, validazione, finalizzazione, pubblicazione e indice per le dieci tracce. |
| FLAC validi, incompleti o duplicati | Accettare crediti compatibili, rifiutare registrazione in conflitto e file corrotti. Un risultato per formato, due formati possono coesistere. |
| HTTP 429 con Retry-After 10700 | Nessuna richiesta anticipata, anche dopo riavvio o scadenza del circuito breve. Coprire anche HTTP-date, 404, 502 e 503. |
| Coda e storage | Due dispositivi, riavvio a metà trasferimento e pubblicazione, cancellazione, reorder, volume scollegato e ricollegato, spazio insufficiente. |
| Compatibilità PWA | iOS Safari e standalone, Android Chrome e standalone, browser desktop. Matrice per Indietro, gesture, viewport, safe area, mini player, Media Session API, anteprime, push, MediaRecorder e prestazioni Liquid Glass in REVISION_PLAN.md. |

## Fixture della Fase 2

- `test_album_fallback_publishes_only_one_file_per_track` usa dieci FLAC Hi-Res con crediti assenti, sufficienti o misti, e dieci possibili risultati Lossless da 44,1 kHz. La versione precedente poteva pubblicare entrambi i tier. Verificare esattamente dieci file, che il secondo tentativo contenga solo i numeri mancanti e che una nuova selezione sovrapposta conservi il file già pubblicato.
- `test_flac_album_keeps_valid_multidisc_tracks` verifica due dischi, FLAC corrotto, errore di tagging, progressi ed LRC. I casi a traccia singola coprono crediti editoriali, ISRC in conflitto, Jam, remix e live. Il test di report album rifiuta riferimenti ambigui.
- `test_audio_publication.py` verifica pubblicazioni sovrapposte, stem concorrenti, conservazione dei file precedenti, LRC per formato e ripresa dopo interruzione fra i link del sidecar e dell’audio. Le fixture del journal forniscono byte sintetici. I test audio preesistenti esercitano separatamente decodifica, JOC e dec3.

Il journal e le ricevute sono in `.proxi-publication/` sotto la destinazione di download. La pubblicazione richiede hard link e lock `flock` sul filesystem locale. Ogni file compare intero, con il relativo LRC già in posizione quando disponibile. Il journal consente di riprendere una pubblicazione interrotta al successivo avvio con la stessa destinazione configurata o al prossimo download verso quella destinazione. L’album può essere osservato mentre le singole tracce vengono pubblicate.

I FLAC tecnicamente validi con identità incerta sono copiati in `$DASHBOARD_DATA/.flac-recovery/`, separatamente per tentativo di download. Non avanzano il conteggio delle tracce pubblicate. La revisione dei file è manuale e l’identificativo della cartella compare nel log del job.

## Fasi 3–5

- `test_deferred_preview_shared_between_panels` verifica due candidati della stessa edizione, una sola risoluzione e un solo probe. Il test Chromium mobile in `test_artist_navigation.py` blocca la risposta Atmos, verifica FLAC disponibile e cambia pannello prima del rilascio.
- Riferimenti aggiornati dall’utente. Getting Older, Billie Eilish, è il positivo storico con ASIN B093JBJWDW. LOCURA (Jam) è il negativo rispetto all’originale. FERITE ha copertura parziale. Le tre tracce dell’esempio sono sintetiche e non identificano i brani effettivamente disponibili. Il caso Pink Floyd simula dieci trasferimenti con associazione e validatore sostituiti per verificare la pubblicazione. Bad Boy mantiene le fixture del resolver. Nessuna eccezione applicativa per brano.
- `tests/test_provider_limits.py` verifica secondi, data HTTP, attese 300/900/10700, simulazione di riavvio, isolamento e client AsyncHttpClient effettivo con httpx.MockTransport. `tests/test_bridge_limits.js` copre anche il preload in un processo Node separato. Le guardie native sono state provate assieme al preload e al registro Python in un container temporaneo.
- La validazione su dispositivi iOS e Android reali e le risposte delle estensioni autentiche rimangono fuori dalla simulazione.

## Fase 9 · Viewport iOS edge-to-edge

Su iPhone con Dynamic Island la Home è il riferimento. Dalla Home aprire Download, un pannello di conferma e la pagina artista. Attendere la fine delle animazioni, i dati SSE e il caricamento delle copertine. Scorrere, tornare indietro, aprire il mini player, ruotare il dispositivo e riaprire la PWA. Controllare che la superficie continui fino ai bordi e che i controlli restino all’interno delle safe area. Ripetere in Safari, con la barra del browser espansa e ritratta, e dalla PWA installata. La prova su iPhone fisico è obbligatoria per chiudere la regressione.

Il confronto nel codice ha individuato tre cambiamenti durante la navigazione: dimensionamento dinamico del canvas con dvh, cambio di overflow della radice su Artista e sostituzione del body con un box fixed alla conferma. La correzione mantiene il documento in flusso come nella Home e ancora il dialog mobile ai quattro lati. Le animazioni di Download e conferma agiscono su elementi interni. Gli inset proteggono la posizione dei controlli. Chromium emulato può verificare geometria, apertura, scorrimento e ripristino, mentre la composizione della Dynamic Island richiede la prova fisica.
