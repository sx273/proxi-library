# Runtime di riferimento

Immagine locale esistente `proxi-library-local:newengine-ui`, ID `sha256:b9ec30a3f843e0235b1e462a3308f815d84ee46c2cb41d671a5d6c1c59acfb35`. Python 3.12.16, Mornye-Python 2.3.6, FastAPI 0.168.0, httpx 0.29.0, lucidadl 1.4.3. Il pin è in `requirements.txt`, condiviso dai target Docker. L’immagine esistente consente di ripetere i test con le medesime dipendenze transitive. Una nuova build può risolvere versioni transitive diverse.

Manifest letti dal container locale fermo. Lo SHA-256 identifica il manifest, senza attestare l’intero bundle. Il benchmark offline usa profili vuoti e sorgenti sintetiche e il runner non accede alle estensioni installate né ai dati di sessione.

| Estensione | Versione | SHA-256 del manifest |
|---|---|---|
| amazon | 2.3.21 | a23e9afdf79f3f35ddc4716eeb27fccafaa0c4dc3cf1ea5841cd8a1cfb9a941e |
| apple-music | 1.5.8 | a4444124ef2f6756ba5fc45683faac01ac3437253d3ce59a153ea57444d7fb64 |
| beatport | 1.0.2 | be98b5579d6585bf09edd0cdff36ec861942b03fde606882afd671fc7624fcac |
| **bugs-music** | **2.0.7** | dd6f126df2fa22c299e8988805f7d8b74e4f797faa5d7d9912f1b070873ee57e |
| deezer | 1.3.12 | e7dace2dba1edfd5b860ceb3033b327c7b7b76582cb0accd410ac5b9ae9b806f |
| genie-music | 2.0.7 | 8ebac0bb35f0b20efcf09eec4449b9744aeffd01a42ae14868de3ed019277384 |
| jellyfin | 1.1.1 | 115f00d32bd657abf248d048469c0c4441a91ca9c8af9603799891b6531641a2 |
| jiosaavn | 1.0.10 | c19fafab26fbf1c641c971216a1b49b1307a0ccd0e87ca4b10915f7cf5c700e5 |
| melon-music | 2.0.7 | b571b12b0f141af592040235ed7412963b8ef478f1291bc94c391bec146caefe |
| qobuz-web | 1.2.29 | b7b48ac2c639026a5cf9a1d21711f2ca1aca622488d1603809bea1f06a368a78 |
| soundcloud | 1.0.16 | 1866400fdd55ba310d4c485aad104bd4328afa632a2719ba4dcab690fda5dfe9 |
| spotify-web | 1.10.6 | 9f87bb8b322869d969d9419de3f3e0ddc8468ec47076a80425a63e88abe537c1 |
| tidal-web | 1.2.19 | 35c422c989de43065cefadd033ce864624a89837b131719e34cd6d3bd050fd39 |
| utilities | 1.1.8 | 4b88b8649770250546748bf8465841a9930b0d8141fc0d40bf36a181375d5fe4 |
| ytmusic-spotiflac | 2.4.9 | a963341da3232ccd2a7e03742c8512f23e2b94c1372830e30f21454a5a36fa18 |

Il normale avvio Proxi può aggiornare le estensioni dal registro. I benchmark evitano tale percorso mediante ambiente offline e controlli di startup Proxi disabilitati. Il pin è applicato al motore Python, mentre l’inventario delle estensioni è una fotografia verificabile. Per confronti futuri con estensioni attive servono gli stessi bundle e una nuova verifica delle impronte prima della prova.
