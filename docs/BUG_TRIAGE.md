# Registro del rapporto indipendente

Fonte locale in sola lettura in `docs/private/`, esclusa da Git e Docker. Base del rapporto `5321385`, base della revisione `d2481f4`. Gli ID seguono il rapporto. La tabella riporta solo metadati e note di lavoro. Le voci fuori ambito restano nell’originale. SHA-256 della copia originale `3715ff07105e857b8ee7eac7470e812ef6e5c2a439c26ecc964524c44e134a8d`.

Stati ammessi: da verificare, confermato, parziale, corretto, falso positivo, superato, fuori ambito. Nelle fasi pertinenti aggiungere causa, fase, evidenza e risultato del test nella colonna Note.

| ID | Gravità originale | Componente | Stato | Note |
|---:|---|---|---|---|
| 1 | Critici | Backend/Deployment | corretto | F6 · Cancellazione persistente e test della soglia di pubblicazione. |
| 2 | Critici | Servizi | parziale | F4 · Ripristinata ricerca Atmos anche con crediti incompleti e verifica tramite ID. Happier Than Ever e Getting Older in fixture, da confermare sui cataloghi reali. |
| 3 | Critici | Servizi | parziale | F4 · marker negativi e booleani testati |
| 4 | Critici | Servizi | da verificare |  |
| 5 | Critici | Servizi | da verificare |  |
| 6 | Critici | Servizi | corretto | F2 · FLAC e Atmos pubblicati con link atomico senza sovrascrittura. Test concorrenti e rollback. |
| 7 | Critici | Servizi | corretto | F2 · journal di pubblicazione recuperabile, rollback dei soli link della transazione e test di interruzione LRC/audio. |
| 8 | Critici | Servizi | parziale | F8 · Limiti per album, tracce e provider con fixture a due album. |
| 9 | Critici | Servizi | parziale | F8 · Staging isolato e limite condiviso di validazione. |
| 10 | Critici | Servizi | parziale | F4 · confinamento dei file riportati alla directory del tentativo |
| 11 | Critici | Servizi | da verificare |  |
| 12 | Critici | Servizi | parziale | F5 · Controllo sospensioni prima di ogni tentativo Atmos |
| 13 | Critici | Servizi | corretto | F6 · Stato e revisioni ricostruiti da SQLite. |
| 14 | Critici | Servizi | da verificare |  |
| 15 | Critici | Servizi | da verificare |  |
| 16 | Critici | Servizi | parziale | F2 · il matching FLAC rifiuta ISRC incompatibili anche con report diretto. Verificare i percorsi Atmos separatamente. |
| 17 | Critici | Servizi | da verificare | F4 · impatto sul chiamante principale non dimostrato, sorgente già validata |
| 18 | Critici | Servizi | da verificare |  |
| 19 | Critici | Servizi | da verificare |  |
| 20 | Critici | Servizi | corretto | F8 · Risultati isolati, pubblicazione con journal e ricevute. |
| 21 | Critici | Frontend | corretto | F6 · Invii concorrenti verificati con un solo job. |
| 22 | Critici | Frontend | da verificare |  |
| 23 | Critici | Frontend | da verificare |  |
| 24 | Critici | Frontend | da verificare |  |
| 25 | Critici | Frontend | da verificare |  |
| 26 | Alti | Backend/Deployment | da verificare |  |
| 27 | Alti | Backend/Deployment | da verificare |  |
| 28 | Alti | Backend/Deployment | da verificare |  |
| 29 | Alti | Backend/Deployment | da verificare |  |
| 30 | Alti | Backend/Deployment | parziale | F1 · pin applicato, gate CI da verificare separatamente |
| 31 | Alti | Backend/Deployment | corretto | F6 · Ripresa dopo interruzione e cancellazione persistente. |
| 32 | Alti | Backend/Deployment | da verificare |  |
| 33 | Alti | Backend/Deployment | da verificare |  |
| 34 | Alti | Backend/Deployment | da verificare |  |
| 35 | Alti | Backend/Deployment | corretto | F7 · Radici esplicite e fixture per radici annidate, incluse Navidrome e migrazione per singola radice. |
| 36 | Alti | Backend/Deployment | corretto | F7 · Indice preservato con disco assente o sostitutivo. Cambio di st_dev verificato con migrazione e rollback cfed7bb in Docker. |
| 37 | Alti | Backend/Deployment | da verificare |  |
| 38 | Alti | Servizi | da verificare |  |
| 39 | Alti | Servizi | da verificare |  |
| 40 | Alti | Servizi | da verificare |  |
| 41 | Alti | Servizi | da verificare |  |
| 42 | Alti | Servizi | da verificare |  |
| 43 | Alti | Servizi | da verificare |  |
| 44 | Alti | Servizi | da verificare |  |
| 45 | Alti | Servizi | corretto | F2 · report univoco e controlli su versione, artista, ISRC e durata per i FLAC diretti. |
| 46 | Alti | Servizi | da verificare |  |
| 47 | Alti | Servizi | da verificare |  |
| 48 | Alti | Servizi | da verificare |  |
| 49 | Alti | Servizi | da verificare |  |
| 50 | Alti | Servizi | da verificare |  |
| 51 | Alti | Servizi | da verificare |  |
| 52 | Alti | Servizi | da verificare |  |
| 53 | Alti | Servizi | da verificare |  |
| 54 | Alti | Servizi | da verificare |  |
| 55 | Alti | Servizi | da verificare |  |
| 56 | Alti | Servizi | da verificare |  |
| 57 | Alti | Servizi | parziale | F2 · validazione per file e fallback per le tracce ancora mancanti. Riferimenti assenti da gestire nella F4. |
| 58 | Alti | Servizi | parziale | F4 · selezione parziale con riferimenti individuali univoci |
| 59 | Alti | Servizi | da verificare |  |
| 60 | Alti | Servizi | da verificare |  |
| 61 | Alti | Servizi | da verificare |  |
| 62 | Alti | Servizi | da verificare |  |
| 63 | Alti | Servizi | da verificare |  |
| 64 | Alti | Servizi | da verificare |  |
| 65 | Alti | Servizi | parziale | F5/F8 · Scadenze persistenti, rivalutazione allo slot e guardia HTTP. Corretto il timeout RPC riprodotto nel preload con scrittura della scadenza rifiutata. Trigger ZimaOS da confermare. |
| 66 | Alti | Servizi | parziale | F5 · Controlli sui trasporti senza dipendere da ContextVar |
| 67 | Alti | Servizi | da verificare |  |
| 68 | Alti | Servizi | da verificare |  |
| 69 | Alti | Servizi | da verificare |  |
| 70 | Alti | Servizi | da verificare |  |
| 71 | Alti | Servizi | da verificare |  |
| 72 | Alti | Servizi | da verificare |  |
| 73 | Alti | Servizi | da verificare |  |
| 74 | Alti | Servizi | da verificare |  |
| 75 | Alti | Servizi | parziale | F5/F11 · Cache e sospensioni del catalogo riusate dal monitor a 15 minuti. |
| 76 | Alti | Servizi | da verificare |  |
| 77 | Alti | Servizi | da verificare |  |
| 78 | Alti | Servizi | parziale | F7 · Identità stabile del job e prenotazione per filesystem corrente verificate con riavvii simulati. Verifica ZimaOS ancora aperta. |
| 79 | Alti | Servizi | da verificare |  |
| 80 | Alti | Servizi | da verificare |  |
| 81 | Alti | Servizi | da verificare |  |
| 82 | Alti | Servizi | da verificare |  |
| 83 | Alti | Servizi | da verificare |  |
| 84 | Alti | Servizi | da verificare |  |
| 85 | Alti | Servizi | da verificare |  |
| 86 | Alti | Servizi | da verificare |  |
| 87 | Alti | Servizi | da verificare |  |
| 88 | Alti | Servizi | da verificare |  |
| 89 | Alti | Servizi | da verificare |  |
| 90 | Alti | Servizi | da verificare |  |
| 91 | Alti | Servizi | da verificare |  |
| 92 | Alti | Frontend | da verificare |  |
| 93 | Alti | Frontend | da verificare |  |
| 94 | Alti | Frontend | da verificare |  |
| 95 | Alti | Frontend | da verificare |  |
| 96 | Alti | Frontend | da verificare |  |
| 97 | Alti | Frontend | da verificare |  |
| 98 | Alti | Frontend | da verificare |  |
| 99 | Alti | Frontend | da verificare |  |
| 100 | Alti | Frontend | da verificare |  |
| 101 | Alti | Frontend | da verificare |  |
| 102 | Alti | Frontend | da verificare |  |
| 103 | Alti | Frontend | da verificare |  |
| 104 | Alti | Frontend | da verificare |  |
| 105 | Alti | Frontend | da verificare |  |
| 106 | Alti | Frontend | parziale | F9 · Layout edge-to-edge uniformato. Conferma obbligatoria su iPhone fisico con Dynamic Island. |
| 107 | Alti | Frontend | da verificare |  |
| 108 | Alti | Frontend | da verificare |  |
| 109 | Alti | Frontend | da verificare |  |
| 110 | Alti | Frontend | da verificare |  |
| 111 | Alti | Frontend | da verificare |  |
| 112 | Alti | Frontend | da verificare |  |
| 113 | Alti | Frontend | da verificare |  |
| 114 | Alti | Frontend | da verificare |  |
| 115 | Alti | Frontend | da verificare |  |
| 116 | Alti | Frontend | da verificare |  |
| 117 | Alti | Frontend | da verificare |  |
| 118 | Alti | Frontend | da verificare |  |
| 119 | Alti | Frontend | da verificare |  |
| 120 | Alti | Frontend | da verificare |  |
| 121 | Alti | Frontend | da verificare |  |
| 122 | Alti | Frontend | da verificare |  |
| 123 | Alti | Frontend | da verificare |  |
| 124 | Alti | Frontend | da verificare |  |
| 125 | Alti | Frontend | da verificare |  |
| 126 | Alti | Frontend | da verificare |  |
| 127 | Alti | Frontend | da verificare |  |
| 128 | Alti | Frontend | da verificare |  |
| 129 | Alti | Frontend | da verificare |  |
| 130 | Alti | Frontend | da verificare |  |
| 131 | Alti | Frontend | da verificare |  |
| 132 | Alti | Frontend | da verificare |  |
| 133 | Alti | Frontend | da verificare |  |
| 134 | Alti | Frontend | da verificare |  |
| 135 | Alti | Frontend | da verificare |  |
| 136 | Alti | Frontend | da verificare |  |
| 137 | Alti | Frontend | da verificare |  |
| 138 | Alti | Frontend | da verificare |  |
| 139 | Alti | Frontend | da verificare |  |
| 140 | Alti | Frontend | da verificare |  |
| 141 | Alti | Test | da verificare |  |
| 142 | Alti | Test | da verificare |  |
| 143 | Alti | Test | da verificare |  |
| 144 | Alti | Test | da verificare |  |
| 145 | Alti | Test | da verificare |  |
| 146 | Alti | Test | da verificare |  |
| 147 | Alti | Test | da verificare |  |
| 148 | Alti | Test | da verificare |  |
| 149 | Alti | Test | da verificare |  |
| 150 | Alti | Test | da verificare |  |
| 151 | Alti | Test | da verificare |  |
| 152 | Alti | Test | da verificare |  |
| 153 | Alti | Test | da verificare |  |
| 154 | Alti | Test | da verificare |  |
| 155 | Medi | Backend/Deployment | da verificare |  |
| 156 | Medi | Backend/Deployment | da verificare |  |
| 157 | Medi | Backend/Deployment | da verificare |  |
| 158 | Medi | Backend/Deployment | da verificare |  |
| 159 | Medi | Backend/Deployment | da verificare |  |
| 160 | Medi | Backend/Deployment | da verificare |  |
| 161 | Medi | Backend/Deployment | corretto | F3 · Preview condivisa. Ripristinati i marker Atmos diretti e verificato l’aggiornamento asincrono del pannello in Chromium. |
| 162 | Medi | Backend/Deployment | da verificare |  |
| 163 | Medi | Backend/Deployment | da verificare |  |
| 164 | Medi | Backend/Deployment | da verificare |  |
| 165 | Medi | Backend/Deployment | corretto | F2/F6 · File ambigui esclusi e riconciliazione tramite ricevute. |
| 166 | Medi | Backend/Deployment | da verificare |  |
| 167 | Medi | Backend/Deployment | da verificare |  |
| 168 | Medi | Backend/Deployment | da verificare |  |
| 169 | Medi | Backend/Deployment | da verificare |  |
| 170 | Medi | Backend/Deployment | da verificare |  |
| 171 | Medi | Backend/Deployment | da verificare |  |
| 172 | Medi | Backend/Deployment | da verificare |  |
| 173 | Medi | Backend/Deployment | da verificare |  |
| 174 | Medi | Backend/Deployment | da verificare |  |
| 175 | Medi | Backend/Deployment | da verificare |  |
| 176 | Medi | Backend/Deployment | da verificare |  |
| 177 | Medi | Backend/Deployment | da verificare |  |
| 178 | Medi | Backend/Deployment | da verificare |  |
| 179 | Medi | Backend/Deployment | da verificare |  |
| 180 | Medi | Backend/Deployment | da verificare |  |
| 181 | Medi | Backend/Deployment | da verificare |  |
| 182 | Medi | Backend/Deployment | da verificare |  |
| 183 | Medi | Backend/Deployment | da verificare |  |
| 184 | Medi | Backend/Deployment | da verificare |  |
| 185 | Medi | Backend/Deployment | da verificare |  |
| 186 | Medi | Servizi | da verificare |  |
| 187 | Medi | Servizi | da verificare |  |
| 188 | Medi | Servizi | da verificare |  |
| 189 | Medi | Servizi | da verificare |  |
| 190 | Medi | Servizi | da verificare |  |
| 191 | Medi | Servizi | da verificare |  |
| 192 | Medi | Servizi | da verificare |  |
| 193 | Medi | Servizi | da verificare |  |
| 194 | Medi | Servizi | da verificare |  |
| 195 | Medi | Servizi | da verificare |  |
| 196 | Medi | Servizi | da verificare |  |
| 197 | Medi | Servizi | da verificare |  |
| 198 | Medi | Servizi | da verificare |  |
| 199 | Medi | Servizi | da verificare |  |
| 200 | Medi | Servizi | da verificare |  |
| 201 | Medi | Servizi | da verificare |  |
| 202 | Medi | Servizi | corretto | F2 · un risultato per traccia, preferenza per prova più forte e quarantena dei file non associabili. |
| 203 | Medi | Servizi | parziale | F4/F8 · Limite di validazione e benchmark sintetico su due album. |
| 204 | Medi | Servizi | da verificare |  |
| 205 | Medi | Servizi | da verificare |  |
| 206 | Medi | Servizi | da verificare |  |
| 207 | Medi | Servizi | da verificare |  |
| 208 | Medi | Servizi | da verificare |  |
| 209 | Medi | Servizi | da verificare |  |
| 210 | Medi | Servizi | da verificare |  |
| 211 | Medi | Servizi | da verificare |  |
| 212 | Medi | Servizi | da verificare |  |
| 213 | Medi | Servizi | parziale | F6/F9 · Coda autorevole con revisione, riordino e viste per album e traccia. |
| 214 | Medi | Servizi | da verificare |  |
| 215 | Medi | Servizi | da verificare |  |
| 216 | Medi | Servizi | da verificare |  |
| 217 | Medi | Servizi | da verificare |  |
| 218 | Medi | Servizi | da verificare |  |
| 219 | Medi | Servizi | da verificare |  |
| 220 | Medi | Servizi | da verificare |  |
| 221 | Medi | Servizi | da verificare |  |
| 222 | Medi | Servizi | da verificare |  |
| 223 | Medi | Servizi | da verificare |  |
| 224 | Medi | Servizi | da verificare |  |
| 225 | Medi | Servizi | da verificare |  |
| 226 | Medi | Servizi | da verificare |  |
| 227 | Medi | Servizi | da verificare |  |
| 228 | Medi | Servizi | da verificare |  |
| 229 | Medi | Servizi | da verificare |  |
| 230 | Medi | Servizi | da verificare |  |
| 231 | Medi | Servizi | da verificare |  |
| 232 | Medi | Servizi | da verificare |  |
| 233 | Medi | Servizi | da verificare |  |
| 234 | Medi | Servizi | da verificare |  |
| 235 | Medi | Servizi | da verificare |  |
| 236 | Medi | Servizi | da verificare |  |
| 237 | Medi | Servizi | da verificare |  |
| 238 | Medi | Servizi | da verificare |  |
| 239 | Medi | Servizi | da verificare |  |
| 240 | Medi | Servizi | da verificare |  |
| 241 | Medi | Servizi | parziale | F5 · Verificati 429 e 503 nel client HTTP nativo e bridge, blocco prima del retry |
| 242 | Medi | Servizi | da verificare |  |
| 243 | Medi | Servizi | da verificare |  |
| 244 | Medi | Servizi | da verificare |  |
| 245 | Medi | Servizi | parziale | F2 · successo finale solo per file validati e pubblicati. Il segnale di recupero trasferimento mantiene la sua semantica. |
| 246 | Medi | Servizi | parziale | F5 · Risultati parziali mantenuti durante sospensione |
| 247 | Medi | Servizi | da verificare |  |
| 248 | Medi | Servizi | da verificare |  |
| 249 | Medi | Servizi | da verificare |  |
| 250 | Medi | Servizi | da verificare |  |
| 251 | Medi | Servizi | da verificare |  |
| 252 | Medi | Servizi | da verificare |  |
| 253 | Medi | Servizi | da verificare |  |
| 254 | Medi | Servizi | da verificare |  |
| 255 | Medi | Servizi | da verificare |  |
| 256 | Medi | Servizi | da verificare |  |
| 257 | Medi | Servizi | da verificare |  |
| 258 | Medi | Servizi | da verificare |  |
| 259 | Medi | Servizi | da verificare |  |
| 260 | Medi | Servizi | da verificare |  |
| 261 | Medi | Servizi | da verificare |  |
| 262 | Medi | Servizi | da verificare |  |
| 263 | Medi | Servizi | da verificare |  |
| 264 | Medi | Servizi | da verificare |  |
| 265 | Medi | Servizi | da verificare |  |
| 266 | Medi | Servizi | da verificare |  |
| 267 | Medi | Servizi | da verificare |  |
| 268 | Medi | Servizi | da verificare |  |
| 269 | Medi | Servizi | da verificare |  |
| 270 | Medi | Servizi | da verificare |  |
| 271 | Medi | Servizi | da verificare |  |
| 272 | Medi | Servizi | da verificare |  |
| 273 | Medi | Servizi | da verificare |  |
| 274 | Medi | Servizi | da verificare |  |
| 275 | Medi | Servizi | da verificare |  |
| 276 | Medi | Servizi | da verificare |  |
| 277 | Medi | Servizi | da verificare |  |
| 278 | Medi | Servizi | da verificare |  |
| 279 | Medi | Servizi | da verificare |  |
| 280 | Medi | Servizi | da verificare |  |
| 281 | Medi | Servizi | da verificare |  |
| 282 | Medi | Servizi | da verificare |  |
| 283 | Medi | Servizi | corretto | F11 · Follow persistente, baseline contro storico e deduplicazione verificate con fixture. |
| 284 | Medi | Servizi | da verificare |  |
| 285 | Medi | Servizi | da verificare |  |
| 286 | Medi | Servizi | da verificare |  |
| 287 | Medi | Servizi | da verificare |  |
| 288 | Medi | Servizi | da verificare |  |
| 289 | Medi | Servizi | da verificare |  |
| 290 | Medi | Servizi | da verificare |  |
| 291 | Medi | Servizi | da verificare |  |
| 292 | Medi | Servizi | da verificare |  |
| 293 | Medi | Servizi | da verificare |  |
| 294 | Medi | Servizi | da verificare |  |
| 295 | Medi | Servizi | da verificare |  |
| 296 | Medi | Servizi | da verificare |  |
| 297 | Medi | Servizi | da verificare |  |
| 298 | Medi | Servizi | da verificare |  |
| 299 | Medi | Servizi | da verificare |  |
| 300 | Medi | Servizi | da verificare |  |
| 301 | Medi | Servizi | da verificare |  |
| 302 | Medi | Frontend | da verificare |  |
| 303 | Medi | Frontend | da verificare |  |
| 304 | Medi | Frontend | da verificare |  |
| 305 | Medi | Frontend | da verificare |  |
| 306 | Medi | Frontend | da verificare |  |
| 307 | Medi | Frontend | da verificare |  |
| 308 | Medi | Frontend | da verificare |  |
| 309 | Medi | Frontend | da verificare |  |
| 310 | Medi | Frontend | da verificare |  |
| 311 | Medi | Frontend | da verificare |  |
| 312 | Medi | Frontend | da verificare |  |
| 313 | Medi | Frontend | da verificare |  |
| 314 | Medi | Frontend | da verificare |  |
| 315 | Medi | Frontend | da verificare |  |
| 316 | Medi | Frontend | da verificare |  |
| 317 | Medi | Frontend | da verificare |  |
| 318 | Medi | Frontend | da verificare |  |
| 319 | Medi | Frontend | da verificare |  |
| 320 | Medi | Frontend | da verificare |  |
| 321 | Medi | Frontend | da verificare |  |
| 322 | Medi | Frontend | da verificare |  |
| 323 | Medi | Frontend | da verificare |  |
| 324 | Medi | Frontend | da verificare |  |
| 325 | Medi | Frontend | da verificare |  |
| 326 | Medi | Frontend | da verificare |  |
| 327 | Medi | Frontend | da verificare |  |
| 328 | Medi | Frontend | da verificare |  |
| 329 | Medi | Frontend | da verificare |  |
| 330 | Medi | Frontend | da verificare |  |
| 331 | Medi | Frontend | da verificare |  |
| 332 | Medi | Frontend | da verificare |  |
| 333 | Medi | Frontend | da verificare |  |
| 334 | Medi | Frontend | da verificare |  |
| 335 | Medi | Frontend | da verificare |  |
| 336 | Medi | Frontend | da verificare |  |
| 337 | Medi | Frontend | da verificare |  |
| 338 | Medi | Frontend | da verificare |  |
| 339 | Medi | Frontend | da verificare |  |
| 340 | Medi | Frontend | da verificare |  |
| 341 | Medi | Frontend | da verificare |  |
| 342 | Medi | Frontend | da verificare |  |
| 343 | Medi | Frontend | da verificare |  |
| 344 | Medi | Frontend | da verificare |  |
| 345 | Medi | Frontend | da verificare |  |
| 346 | Medi | Frontend | da verificare |  |
| 347 | Medi | Frontend | da verificare |  |
| 348 | Medi | Frontend | da verificare |  |
| 349 | Medi | Frontend | da verificare |  |
| 350 | Medi | Frontend | da verificare |  |
| 351 | Medi | Frontend | da verificare |  |
| 352 | Medi | Frontend | da verificare |  |
| 353 | Medi | Frontend | da verificare |  |
| 354 | Medi | Frontend | da verificare |  |
| 355 | Medi | Frontend | da verificare |  |
| 356 | Medi | Frontend | da verificare |  |
| 357 | Medi | Frontend | da verificare |  |
| 358 | Medi | Frontend | da verificare |  |
| 359 | Medi | Frontend | da verificare |  |
| 360 | Medi | Frontend | da verificare |  |
| 361 | Medi | Frontend | da verificare |  |
| 362 | Medi | Frontend | da verificare |  |
| 363 | Medi | Frontend | da verificare |  |
| 364 | Medi | Frontend | da verificare |  |
| 365 | Medi | Frontend | da verificare |  |
| 366 | Medi | Frontend | da verificare |  |
| 367 | Medi | Frontend | da verificare |  |
| 368 | Medi | Frontend | da verificare |  |
| 369 | Medi | Frontend | da verificare |  |
| 370 | Medi | Frontend | da verificare |  |
| 371 | Medi | Frontend | da verificare |  |
| 372 | Medi | Frontend | da verificare |  |
| 373 | Medi | Frontend | da verificare |  |
| 374 | Medi | Frontend | da verificare |  |
| 375 | Medi | Frontend | da verificare |  |
| 376 | Medi | Frontend | da verificare |  |
| 377 | Medi | Frontend | da verificare |  |
| 378 | Medi | Frontend | da verificare |  |
| 379 | Medi | Frontend | da verificare |  |
| 380 | Medi | Frontend | da verificare |  |
| 381 | Medi | Frontend | da verificare |  |
| 382 | Medi | Frontend | da verificare |  |
| 383 | Medi | Frontend | da verificare |  |
| 384 | Medi | Frontend | da verificare |  |
| 385 | Medi | Frontend | da verificare |  |
| 386 | Medi | Test | da verificare |  |
| 387 | Medi | Test | da verificare |  |
| 388 | Medi | Test | da verificare |  |
| 389 | Medi | Test | da verificare |  |
| 390 | Medi | Test | da verificare |  |
| 391 | Medi | Test | da verificare |  |
| 392 | Medi | Test | da verificare |  |
| 393 | Medi | Test | da verificare |  |
| 394 | Medi | Test | da verificare |  |
| 395 | Medi | Test | da verificare |  |
| 396 | Medi | Test | da verificare |  |
| 397 | Medi | Test | da verificare |  |
| 398 | Bassi | Backend/Deployment | da verificare |  |
| 399 | Bassi | Backend/Deployment | da verificare |  |
| 400 | Bassi | Backend/Deployment | da verificare |  |
| 401 | Bassi | Backend/Deployment | da verificare |  |
| 402 | Bassi | Backend/Deployment | da verificare |  |
| 403 | Bassi | Backend/Deployment | da verificare |  |
| 404 | Bassi | Backend/Deployment | da verificare |  |
| 405 | Bassi | Backend/Deployment | da verificare |  |
| 406 | Bassi | Backend/Deployment | da verificare |  |
| 407 | Bassi | Backend/Deployment | da verificare |  |
| 408 | Bassi | Backend/Deployment | da verificare |  |
| 409 | Bassi | Backend/Deployment | da verificare |  |
| 410 | Bassi | Backend/Deployment | da verificare |  |
| 411 | Bassi | Backend/Deployment | da verificare |  |
| 412 | Bassi | Backend/Deployment | da verificare |  |
| 413 | Bassi | Backend/Deployment | da verificare |  |
| 414 | Bassi | Backend/Deployment | da verificare |  |
| 415 | Bassi | Backend/Deployment | da verificare |  |
| 416 | Bassi | Backend/Deployment | da verificare |  |
| 417 | Bassi | Backend/Deployment | da verificare |  |
| 418 | Bassi | Backend/Deployment | da verificare |  |
| 419 | Bassi | Backend/Deployment | da verificare |  |
| 420 | Bassi | Backend/Deployment | da verificare |  |
| 421 | Bassi | Backend/Deployment | da verificare |  |
| 422 | Bassi | Servizi | da verificare |  |
| 423 | Bassi | Servizi | da verificare |  |
| 424 | Bassi | Servizi | da verificare |  |
| 425 | Bassi | Servizi | da verificare |  |
| 426 | Bassi | Servizi | da verificare |  |
| 427 | Bassi | Servizi | da verificare |  |
| 428 | Bassi | Servizi | da verificare |  |
| 429 | Bassi | Servizi | da verificare |  |
| 430 | Bassi | Servizi | da verificare |  |
| 431 | Bassi | Servizi | da verificare |  |
| 432 | Bassi | Servizi | da verificare |  |
| 433 | Bassi | Servizi | da verificare |  |
| 434 | Bassi | Servizi | da verificare |  |
| 435 | Bassi | Servizi | da verificare |  |
| 436 | Bassi | Servizi | da verificare |  |
| 437 | Bassi | Servizi | da verificare |  |
| 438 | Bassi | Servizi | da verificare |  |
| 439 | Bassi | Servizi | da verificare |  |
| 440 | Bassi | Servizi | da verificare |  |
| 441 | Bassi | Servizi | da verificare |  |
| 442 | Bassi | Servizi | da verificare |  |
| 443 | Bassi | Servizi | da verificare |  |
| 444 | Bassi | Servizi | da verificare |  |
| 445 | Bassi | Servizi | da verificare |  |
| 446 | Bassi | Servizi | da verificare |  |
| 447 | Bassi | Servizi | da verificare |  |
| 448 | Bassi | Servizi | da verificare |  |
| 449 | Bassi | Servizi | da verificare |  |
| 450 | Bassi | Servizi | da verificare |  |
| 451 | Bassi | Servizi | da verificare |  |
| 452 | Bassi | Servizi | da verificare |  |
| 453 | Bassi | Servizi | da verificare |  |
| 454 | Bassi | Servizi | da verificare |  |
| 455 | Bassi | Servizi | da verificare |  |
| 456 | Bassi | Servizi | da verificare |  |
| 457 | Bassi | Servizi | da verificare |  |
| 458 | Bassi | Servizi | da verificare |  |
| 459 | Bassi | Servizi | da verificare |  |
| 460 | Bassi | Servizi | da verificare |  |
| 461 | Bassi | Servizi | da verificare |  |
| 462 | Bassi | Servizi | da verificare |  |
| 463 | Bassi | Servizi | da verificare |  |
| 464 | Bassi | Servizi | da verificare |  |
| 465 | Bassi | Servizi | da verificare |  |
| 466 | Bassi | Servizi | da verificare |  |
| 467 | Bassi | Servizi | da verificare |  |
| 468 | Bassi | Servizi | da verificare |  |
| 469 | Bassi | Servizi | da verificare |  |
| 470 | Bassi | Servizi | da verificare |  |
| 471 | Bassi | Servizi | da verificare |  |
| 472 | Bassi | Servizi | da verificare |  |
| 473 | Bassi | Servizi | da verificare |  |
| 474 | Bassi | Servizi | da verificare |  |
| 475 | Bassi | Servizi | da verificare |  |
| 476 | Bassi | Servizi | da verificare |  |
| 477 | Bassi | Servizi | da verificare |  |
| 478 | Bassi | Servizi | da verificare |  |
| 479 | Bassi | Servizi | da verificare |  |
| 480 | Bassi | Servizi | da verificare |  |
| 481 | Bassi | Servizi | da verificare |  |
| 482 | Bassi | Servizi | da verificare |  |
| 483 | Bassi | Servizi | da verificare |  |
| 484 | Bassi | Servizi | da verificare |  |
| 485 | Bassi | Servizi | da verificare |  |
| 486 | Bassi | Servizi | da verificare |  |
| 487 | Bassi | Servizi | da verificare |  |
| 488 | Bassi | Frontend | da verificare |  |
| 489 | Bassi | Frontend | da verificare |  |
| 490 | Bassi | Frontend | da verificare |  |
| 491 | Bassi | Frontend | da verificare |  |
| 492 | Bassi | Frontend | da verificare |  |
| 493 | Bassi | Frontend | da verificare |  |
| 494 | Bassi | Frontend | da verificare |  |
| 495 | Bassi | Frontend | da verificare |  |
| 496 | Bassi | Frontend | da verificare |  |
| 497 | Bassi | Frontend | da verificare |  |
| 498 | Bassi | Frontend | da verificare |  |
| 499 | Bassi | Frontend | da verificare |  |
| 500 | Bassi | Frontend | da verificare |  |
| 501 | Bassi | Frontend | da verificare |  |
| 502 | Bassi | Frontend | da verificare |  |
| 503 | Bassi | Frontend | da verificare |  |
| 504 | Bassi | Frontend | da verificare |  |
| 505 | Bassi | Frontend | da verificare |  |
| 506 | Bassi | Frontend | da verificare |  |
| 507 | Bassi | Frontend | da verificare |  |
| 508 | Bassi | Frontend | da verificare |  |
| 509 | Bassi | Frontend | da verificare |  |
| 510 | Bassi | Frontend | da verificare |  |
| 511 | Bassi | Frontend | da verificare |  |
| 512 | Bassi | Frontend | da verificare |  |
| 513 | Bassi | Frontend | da verificare |  |
| 514 | Bassi | Frontend | da verificare |  |
| 515 | Bassi | Frontend | da verificare |  |
| 516 | Bassi | Frontend | da verificare |  |
| 517 | Bassi | Frontend | da verificare |  |
| 518 | Bassi | Frontend | da verificare |  |
| 519 | Bassi | Frontend | da verificare |  |
| 520 | Bassi | Frontend | da verificare |  |
| 521 | Bassi | Frontend | da verificare |  |
| 522 | Bassi | Frontend | da verificare |  |
| 523 | Bassi | Frontend | da verificare |  |
| 524 | Bassi | Frontend | da verificare |  |
| 525 | Bassi | Frontend | da verificare |  |
| 526 | Bassi | Frontend | da verificare |  |
| 527 | Bassi | Frontend | da verificare |  |
| 528 | Bassi | Frontend | da verificare |  |
| 529 | Bassi | Frontend | da verificare |  |
| 530 | Bassi | Frontend | da verificare |  |
| 531 | Bassi | Frontend | da verificare |  |
| 532 | Bassi | Frontend | da verificare |  |
| 533 | Bassi | Frontend | da verificare |  |
| 534 | Bassi | Frontend | da verificare |  |
| 535 | Bassi | Frontend | da verificare |  |
| 536 | Bassi | Frontend | parziale | F9 · Album attivi con superficie Liquid Glass e layout adattivo. |
| 537 | Bassi | Frontend | parziale | F9 · Callback condiviso Mornye isolato per tentativo. Test paralleli, fallback, ETA, riepilogo album e riconnessione SSE superati offline. Verificare su trasferimenti reali. |
| 538 | Bassi | Frontend | parziale | F9 · Provider e countdown mantenuti nei job sospesi. |
| 539 | Bassi | Frontend | parziale | F9 · Riordino persistente e controlli da tastiera/touch. |
| 540 | Bassi | Frontend | parziale | F9 · Dialog e navigazione con canvas comune. Richiesta prova iPhone fisico. |
| 541 | Bassi | Test | da verificare |  |
| 542 | Bassi | Test | da verificare |  |
| 543 | Bassi | Test | da verificare |  |
| 544 | Bassi | Test | da verificare |  |
| 545 | Bassi | Test | parziale | F9 · Corretti focus e dimensioni standalone, rimosso offset body. Chromium mobile emulato, restano bande e Dynamic Island da verificare su iPhone fisico. |

## Regressioni successive al rapporto

- Mornye manual validation · implemented as an explicit action with per-record outcomes, a loopback callback and masked manual entry. Offline fixtures verify persistence, backoff and one exchange per record. The real gateway callback or grant display still needs the controlled ZimaOS trial.

- Mornye manual validation · blocked at the mobile callback feasibility gate. Utilities 1.1.9 replaces per-attempt state with the namespace and documents a challenge flow without callback delivery. A loopback mock with a redirect can persist a session. A mock without a redirect times out before exchange. The FLAC manifests share one backoff group and resolve to four separate session records.

- Mornye solver popup · download verification events no longer open the viewer. An active deadline on a shared signed gateway now stops the FLAC ladder before caching a quality ceiling. The queue shows the suspension and keeps manual retry behind the deadline. The installed Utilities version lacks a supported standalone manual validation flow.

- Mornye verification dialog · an INFO event suppressed by the 2.3.6 parent logger prevented profile discovery. The fix enables the filtered verification emitters, accepts both signed-session logger names and checks the active profile and RFB readiness. The dashboard checks session status during a native transfer, including when the queue revision stays stable. An offline noVNC fixture verifies user input and teardown. Live ZimaOS verification is pending.
- Mornye upgrade audit · 2.4.7 skips the Lossless request after a definitive Hi-Res failure in the existing offline quality ladder regression. Keep the 2.3.6 pin and Playwright Chromium until an upgrade can preserve the required behavior.
- Artist collection artwork · the fresh Docker build reports two requests where `test_store_sheet_and_artist_collections` expects one. The same assertion fails on `086b6d5` with that dependency set. The complete suite passes with the existing local image.

- Web Push · parziale. Il 204 conferma solo la registrazione. Eccezioni durante l’invio potevano arrestare il worker e la deduplicazione poteva sopprimere il completamento dopo un esito parziale. Aggiunti test offline, diagnostica e invio di prova al singolo dispositivo. Recapito Apple da verificare.
- Dashboard ZimaOS · corretto secondo la prova in produzione dell’utente con il Compose remoto 2a91c1e. File mantenuto invariato.
- Priorità FLAC · corretto localmente. Passaggi Hi-Res e Lossless separati, recupero delle sole tracce mancanti, qualità misurata e downgrade visibile. Fixture con 16 bit / 44,1 kHz e timeout nel passaggio Hi-Res.
- Conferma Atmos · corretto localmente. Pulsante indipendente dal probe, tre stati informativi, candidati identificabili e cache limitata agli esiti conclusivi. Avvisi e navigazione verificati con fixture e Chromium mobile emulato.
- Album Atmos Amazon · corretto localmente. Il filtro dei tag e il vincolo al report individuale scartavano file prima della verifica tecnica. Ripristinati probe informativo e associazione per titolo o nome file con conflitti espliciti esclusi. La fixture da 16 tracce completa il primo passaggio Amazon. Resta la prova reale su ZimaOS.
- Flash all’avvio · corretto localmente. CSS critico inline, copertura opaca dal primo frame, font asincrono e timeout di recupero. Verificato con cache fredda e CSS ritardato in Chromium mobile.
- Installazione Android e attribuzione familiare · verificati localmente manifest, prompt simulato, nome modificabile con ID stabile, storico SQLite precedente, riepilogo Web Push e apertura del job simulata. Restano le prove di installazione, tastiera e recapito su dispositivi fisici.
- Atmos Amazon e fallback superfluo · riprodotto su b421973 e corretto offline. Un solo risultato skipped per la sorgente album poteva escludere tutti i file dalla scansione. Riconciliazione prima del fallback, pubblicazione per provider e recupero locale persistente. Le fixture positive simulano JOC e complessità, la prova reale su ZimaOS resta aperta.
- Sospensioni e progresso · verificati offline timer di 300 secondi, attesa senza occupare lo slot, ripresa limitata sul provider originale, reset della telemetria e isolamento dei tentativi. Verificare su ZimaOS le scadenze reali e i log di Turnstile.
- Introduzione del profilo · pagina bianca a tutto schermo al posto del dialog. Sequenza splash, lettere, campo e Store verificata in Chromium emulato, inclusi skip e reduced motion. Restano le prove fisiche iOS e Android.

- Risoluzione album Amazon · la sostituzione dell'URL originale era una differenza dimostrata rispetto a newEngine. Ripristinata la sorgente nativa per l'album, mantenendo la riconciliazione dei file già trasferiti e i controlli tecnici. Caso reale delle cinque tracce e disponibilità del catalogo ancora aperti. Diagnostica a richiesta, senza comparazioni automatiche in produzione.
- Fallback e retry Atmos · lo stop anticipato per provider sospeso e il log prima della verifica della sorgente successiva erano difetti del ciclo. Corretto il passaggio alle alternative, con sospensioni autentiche ancora attive e causa per traccia sconosciuta quando manca un evento correlabile. La provenienza del Retry-After Apple di circa 50.000 secondi resta da verificare sul prossimo evento spontaneo.
- Frammentazione album · introdotta l'identità di edizione persistente nell'indice, separata dai metadati di richiesta. La CLI di riparazione usa solo abbinamenti univoci e produce un dry-run. La frammentazione dei file originali SILK ROAD/PASSI e il raggruppamento con il PID effettivo di Navidrome restano da verificare.
- Copertura stabilizzazione · la fixture 11+5 pubblica i file Amazon e invia a Tidal le sole tracce mancanti con il timer Apple attivo. Passano sospensione globale, scadenze persistenti, errori misti e riparazione FLAC/M4A. Il test Chromium sullo sfondo della navigazione artista fallisce anche sulla baseline cedbe71 e resta aperto fuori dal perimetro di questa fase.

- Amazon Atmos · 41de4fb ha pubblicato tutti i 10 file effettivamente trasferiti su ZimaOS. Restano cinque HTTP 404 sistematici e un errore di verifica su Getting Older. Ripristinati input originali anche nei singoli e osservazione nativa senza copiare il provider. La fixture confronta i dati RPC con newEngine, mentre la causa dei 404 reali resta aperta.
- Esiti e timer Amazon · il report legacy riduce l'album a un esito e il confronto tra chiavi intere e testuali falsava i trasferimenti. Correlati gli eventi del worker, con verifica individuale distinta dalla sospensione. Conservata la scadenza autentica Apple e aggiornati gli asset PWA.
- Verifiche baseline 41de4fb · superata la fixture nativa comparativa 10+6 e confermato l'esito intermittente del test Chromium sulla stessa baseline. Nessuna nuova regressione rilevata nei test FLAC, Hi-Res, coda, pubblicazione o Web Push.

- Timer Atmos · separata l'osservazione HTTP dal report tardivo. Il timer persistito resta invariato durante i replay e può sbloccare la coda anche senza diagnostica sessioni.
- Completamento album · Apple può completare un parziale Amazon a partire dall'album originale. Pubblicazione selettiva e stop immediato quando non restano tracce mancanti. Ripresa Amazon sulle mancanti dopo la sospensione Apple. Il risultato del catalogo reale resta da verificare.
- Finalizzazione e coda · gli errori isolati lasciano procedere il fallback. Gli errori sistemici fermano il job. Il dispatcher recupera le eccezioni e libera sempre lo slot al termine.
- Verifica locale da b0b1378 · 285 Python e 15 JavaScript superati in Docker senza rete. Nessun fallimento da attribuire alla baseline nella suite finale.

- Bordo copertina nello sheet da `8dd2cca` · la copertina quadrata terminava prima della sfumatura esterna. La maschera segue ora i bordi dell’immagine e il gradiente prosegue nello sfondo dello sheet. Estesa anche la dissolvenza della foto artista.
- Logo artista · verifica offline con PNG trasparente, logo assente, omonimi, timeout e HTTP 429. Il nome rimane visibile durante il caricamento e in caso di esito inconclusivo. Gli esiti positivi e negativi e la sospensione dedicata sopravvivono al riavvio.

- Coda persistente · le chiavi delle richieste concluse e le righe nascoste potevano conservare un effetto sulla deduplica. La migrazione ripulisce le chiavi orfane e conserva l'evidenza delle pubblicazioni con file presente. Il caso reale Drillionaire resta da riverificare sulla libreria interessata.
- Atmos · escluso TIDAL dalla selezione di sorgenti e sospensioni. Le scadenze autentiche governano le riprese automatiche, con un limite persistente di tre. Il probe resta informativo.
- Logo artista · il candidato Apple unico con nome esatto può essere usato anche con discografie divergenti. Le cache negative precedenti vengono rivalutate. Il crossfade usa blur e opacità, con filtro disattivato al termine sul logo.

- Coda 409 dopo rimozione · riprodotta in fixture la divergenza fra pubblicazione verificata in SQLite e ownership prima dell'aggiornamento dell'indice. Preview, aggiornamento dello sheet e submit usano la stessa evidenza. Verificati anche i retry di un sottoinsieme e i vecchi file fuori libreria. Il ramo scattato nel caso Drillionaire reale va letto dal log `Conflitto coda branch=` alla prossima occorrenza.

- Atmos Drillionaire · riprodotte con fixture le divergenze di featuring e ISRC al momento dell'associazione. Verificati la pubblicazione parziale, il tentativo individuale prima del fallback e lo stop quando non restano tracce mancanti. La disponibilità reale di FASHION e CHIAMA presso i provider resta da verificare.

- FASHION · la mancata consegna e una conferma di indisponibilità Atmos producono esiti separati. La fixture verifica il rifiuto della variante stereo e la richiesta individuale dopo il tentativo album. I log di produzione restano necessari per stabilire quale ramo interessa FASHION.
- Alias thasup · normalizzazione in scrittura su FLAC e M4A. La riparazione delle copie esistenti riusa rapporto, backup e verifica dei pacchetti. Le librerie di produzione restano da elaborare tramite la CLI.

- FASHION · la fixture riproduce l'ID artista Apple restituito al posto di un ID traccia. La risoluzione scarta l'entità incompatibile, prosegue la ricerca e può ancorare la traccia all'album nativo italiano. Il trasferimento reale resta da verificare.
- FASHION senza riferimento Apple · se il catalogo predefinito non risolve l'album, il cambio di storefront non dispone di un ID da riusare. La fixture di regressione riproduce il caso e verifica la scoperta dell'album IT seguita dall'ancoraggio della traccia, anche con una durata diversa. Verificata la precedenza dei trasferimenti esistenti in Atmos e FLAC. La disponibilità reale di FASHION rimane aperta.
- Sfondo nero all'uscita dall'artista · la cronologia nascondeva la pagina prima di mostrare la destinazione. La destinazione viene ora ripristinata sotto una copia transitoria dell'artista. Le nuove navigazioni annullano la transizione precedente.
