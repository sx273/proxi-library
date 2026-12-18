# Revisione generale di Proxi Library

Base approvata `newEngine-ui:d2481f4`. Riferimenti `newEngine:2b2b5b6` e Mornye-Python Web UI 2.3.6. La fase di analisi ha verificato che la Web UI Python usa una coda persistente single-user con un worker e concorrenza separata per traccia. Il progetto ufficiale Flutter/Rust ha un motore e un versionamento distinti.

| Fase | Obiettivo, interventi e accettazione | Dipende da |
|---|---|---|
| 1 · P0 | Bloccare il runtime, isolare i tre riferimenti, misurare e registrare test e protezioni. Rapporto #30, #31, #541–545. | Analisi |
| 2 · P0 | In `_finalize_flac_results` e `_publish_audio_files` scegliere un solo risultato per registrazione e formato. Validare, conservare i file ambigui fuori dall’indice e pubblicare atomicamente. Testare doppio risultato Hi-Res/Lossless, conflitto d’identità, corruzione, sidecar e interruzioni. #6, #7, #16, #45, #57, #202, #242–247. | 1 |
| 3 · P0 | In `_load_candidate_preview` e `preview_mornye` rendere disponibile la tracklist prima del probe Atmos. Condividere richieste per edizione e riusare i metadati nativi. Testare richieste simultanee, cache e navigazione rapida sui browser target. #106, #161. | 1 |
| 4 · P0 | In `download_mornye` riusare sorgenti e report nativi, eliminare aperture e risoluzioni ridondanti, recuperare solo tracce mancanti. Confrontare fallback nativo vincolato e recupero esplicito, mantenendo codec, qualità, JOC, dec3 e integrità. Testare i casi Atmos storici e album parziali. #2–5, #8–19, #197, #241–246. | 2, 3 |
| 5 · P0 | Coordinare Retry-After, circuit breaker e cooldown con scadenze persistenti, per l’ambito reale del limite. Verificare anche i retry interni con orologio simulato, HTTP 404/429/502/503 e autenticazione. #12, #65, #66, #75, #241. | 4 |
| 6 · P0 | Sostituire stato in memoria e blocco globale con job e tracce persistenti, prenotazioni, cancellazione e pubblicazioni riconciliabili. Valutare JobQueue, JobControl e QueueService; mantenere una sola fonte autorevole. Snapshot HTTP, revisioni e SSE con polling di riserva. Testare riapertura, altri dispositivi, riavvio e invii concorrenti. #1, #13, #21, #31, #165, #213. | 2, 4, 5 |
| 7 · P1 | Radici indicizzate esplicite, destinazioni scrivibili, predefinita e selezione manuale o automatica opzionale. Identità del volume, controllo spazio, storage stabile per job, indice unico e record preservati se offline. Compatibilità Docker/ZimaOS/Navidrome senza migrazione della musica. #35, #36, #78. | 2, 6 |
| 8 · P1 | Configurare concorrenza album, tracce, provider e validazione. Isolare i risultati e verificare stato globale delle estensioni. Valutare due album dopo benchmark contro uno. #8, #9, #20, #65, #203. | 5, 6, 7 |
| 9 · P1 | Schermata Download Liquid Glass con album attivi ed elenco ordinabile, barre per traccia, velocità, provider, countdown, annullamento, temi e pannelli espandibili. Testare input touch, tastiera, navigazione e mini player. #106, #213, #536–540, #545. | 6 |
| 10 · P1 | Web Push e service worker sull’origine HTTPS privata, VAPID, preferenze, sottoscrizioni e riepiloghi per job. Testare consegna con PWA chiusa, link diretto e deduplica dopo riavvio sui dispositivi supportati. | 6, 7 |
| 11 · P2 | Artist Follow con stato server, cache `artist_catalog.py`, intervallo iniziale di 15 minuti soggetto ai limiti del catalogo, deduplica e nessuna notifica storica. Home e link alla pubblicazione. #75, #283. | 10 |
| 12 · P2 | Correggere anteprime, poi Upgrade Library e Discovery. Riutilizzare indice, catalogo, player e cache; preservare l’identità della registrazione e le protezioni degli URL. | Servizi stabili |
| 13 · P3 | Verificare viewport e safe area su iPhone e Android, nelle modalità browser e standalone. Usare il commit `9fdf419` come riferimento. | Dispositivi |
| 14 · P3 | Riprendere Proxi Listen da `artist_experience_plan.txt` e verificare microfono, MediaRecorder, tipi supportati, HTTPS, privacy e navigazione. | Priorità precedenti |

I rischi principali sono regressioni di identità e qualità, retry troppo precoci, stato condiviso tra job, perdita di file dopo un riavvio e scritture su un volume sostitutivo. Le fasi 2–8 verificano questi invarianti prima di alzare la concorrenza. Il registro conserva le 545 voci con priorità originale e traccia l’esito di ciascuna verifica.

## Compatibilità trasversale

Un’unica codebase con API web standard e feature detection. Copertura nelle fasi 3, 6, 9–14 su iOS Safari e PWA standalone, Android Chrome e PWA standalone e browser desktop. Per la coda e i pannelli verificare Indietro, gesture, touch e focus, riapertura e sincronizzazione. Per Liquid Glass misurare fluidità, scrolling e aggiornamenti di molte tracce su mobile. Verificare viewport e safe area con rotazione e barre del browser, mini player e anteprime con cambio pannello e ritorno in foreground, Media Session API con fallback ai comandi in pagina. Verificare service worker, permessi, notifica e deep link su HTTPS e il fallback in-app quando Web Push manca. Per Proxi Listen rilevare MediaRecorder e i tipi MIME supportati prima della registrazione. I test su dispositivi reali restano distinti dai test automatici desktop.

## Esiti e limiti della fase di analisi

La preview può attendere il probe Atmos. Il ciclo FLAC corrente può pubblicare un file associato e un risultato incerto con hash diverso. La causa del duplicato osservato, i tempi reali e la disponibilità attuale dei provider richiedono evidenze successive. Il limite nativo 429 di 900 s e il circuito di 300 s non coprono un Retry-After di 10700 s. Verificare il percorso effettivo prima di eventuali prove reali.
