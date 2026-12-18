# Decisioni tecniche

| Decisione approvata | Motivazione e verifica |
|---|---|
| Mornye-Python 2.3.6 come baseline | Stesso motore per i tre riferimenti. Aggiornamento 2.3.7 rinviato. Consultare RUNTIME_BASELINE.md. |
| Valutare prima i componenti nativi | Riutilizzare trasferimento, risoluzione e report; verificare fallback e coda rispetto ai requisiti di qualità, pubblicazione e ripristino. Una sola coda autorevole. |
| Un risultato per registrazione e formato | I metadati editoriali imperfetti sono accettabili quando l’identità è affidabile. FLAC e Atmos possono coesistere. Verificare integrità FLAC e preservare JOC, dec3 e pacchetti audio. |
| Rispettare integralmente Retry-After | Verificare ogni percorso, inclusi tentativi interni a Mornye, prima di eventuali download reali. Protezioni dei provider e guardie invariate. |
| Una sola codebase web | iOS Safari e PWA, Android Chrome e PWA, browser desktop. Usare feature detection e testare i comportamenti elencati nel piano. |
| Baseline prima degli interventi applicativi | Fase 1 limitata a documentazione, pin del runtime, diagnostica, ambienti isolati e misurazioni. |
| Diagnostica con `PROXI_TIMING=1` | Log a nomi di fase fissi con millisecondi ed esito del ritorno. Spenta per impostazione predefinita. Misura chiamate aggregate, compresi attese e retry interni. |

## Fase 4

La verifica della funzione nativa `_quality_passes` di Mornye 2.3.6 ha restituito Hi-Res → Lossless per FLAC e Atmos → Hi-Res → Lossless per Atmos con fallback attivo. L’ultima passata nativa consente fallback al provider. Proxi conserva tentativi espliciti rigorosi per evitare degradazioni e recuperare per numero di traccia anche dopo un errore locale di validazione. Delega trasferimento, controllo dei worker e report al motore. I marker del catalogo sono indizi, con copertura parziale visualizzata per le tracce identificate.

## Fase 5

Le scadenze persistenti sono file vuoti denominati per timestamp, sotto `$MORNYE_DATA_DIR/.proxi-limits/<ambito>`. Il bridge registra la scadenza nella propria directory autorizzata. Il registro Python ne acquisisce il massimo alla lettura. Il limite globale di Mornye conserva precedenza sulle singole estensioni. Gli ambiti indipendenti possono proseguire durante un limite locale. I retry di traccia sono esplicitamente a zero. Il client Mornye usa un adattamento in memoria di `_client`, `_raise_for_status`, `_wait_strategy` e del cooldown nativo. Il preload Node aggiuntivo intercetta le chiamate HTTP/HTTPS del bridge 2.3.6. Verificare nuovamente tutti questi punti di integrazione a ogni aggiornamento Mornye. Restano da verificare separatamente eventuali trasporti specifici di estensioni esterne, servizi di firma e risposte che non espongono Retry-After.
