# Proxy-Library user guide

Install the app using the [quick start](../README.md#quick-start). Keep using the same private address so the browser can find the profile, installation, and permissions saved for that address. The labels in bold match the Italian interface.

## 1. Open or install the app on your phone

You can open the server address in your browser from a trusted network. For PWA installation and notifications, use a **private HTTPS** address that your phone can reach. The [ZimaOS HTTPS walkthrough](../README.md#zimaos-https-notifications) covers Tailscale Serve, the Compose environment settings, and container recreation.

- **iPhone.** Open the address in Safari. From the Share menu, choose Add to Home Screen, turn on Open as Web App if offered, and tap Add. Launch Proxy-Library from the new icon. [Apple instructions](https://support.apple.com/en-us/guide/iphone/iphea86e5236/ios).
- **Android.** Open the address in Chrome. If **Installa Proxi Library** is available in **Impostazioni**, tap it and confirm. You can also install from Chrome's menu. [Chrome instructions](https://support.google.com/chrome/answer/9658361?co=GENIE.Platform%3DAndroid&hl=en).

On first launch, **Come ti chiami?** appears after the splash screen. Enter a name and tap **Continua**, or choose **Salta**. The browser saves the name and uses it to attribute download requests. To change it, go to **Impostazioni → Profilo di questo browser → Salva nome**.

## 2. Choose a search source

In the **Store**, tap **Proxi-Mornye** or **Amazon (Lucida)** below the search field. You can also change the source under **Impostazioni → Sorgente di ricerca → Salva impostazioni**.

| Source | When to use it |
| --- | --- |
| **Proxi-Mornye** | Recommended for everyday use because of its broader catalog. It offers FLAC and lets you request Dolby Atmos where available. |
| **Amazon (Lucida)** | A working FLAC alternative for releases available on lucida.to, with a much smaller catalog than Proxi-Mornye. If a session needs setup, use **Impostazioni → Sessione lucida.to → Prepara**. |

## 3. Explore the Store and search

1. Tap **Home** to return to the **Store**. In **Artisti più ascoltati**, swipe through the cards or use the arrows. Select an artist to see **Ultime uscite**, then tap the artist's name to open their page.
2. In **Consigliati per te**, choose **Gusti** for recommendations based on the artists in your library, or **Casuale** to explore. Use **Aggiorna** to refresh both the recommendations and the carousel selection.
3. Use **Cerca artista, brano o album** in the Store or open the **Cerca** tab. Enter a name or title and tap **Cerca**. Tap an artist's name to open their page, or an album or track title to open its preview.

## 4. Browse an artist and follow releases

1. An artist page shows the portrait and an official Apple Music artist logo when the app can verify and display it. Otherwise, the page displays the artist's name.
2. Browse sections such as **Ultime uscite**, **Album**, **Singoli ed EP**, and **Brani popolari**. **Vedi tutto** opens the full section. Where **Dal più recente** appears, tap it to reverse the sort order.
3. Tap **Segui** with the **+** symbol. The check mark shows that you follow the artist. Discovered new releases appear under **Dagli artisti che segui** in the Store. Tap **Segui** again to unfollow.

## 5. Select tracks and an audio format

1. Open an album or track and wait for the preview. From a single-track preview, tap the album title, when available, to open the full edition.
2. Select the tracks you want. In an album, use **Seleziona tutte** or **Deseleziona tutte**. A **✓** means **Già presente**, indicating that the track is already in your library. Tracks already present in the requested format are excluded from the download selection. An album marked **Presente in parte** may still have missing tracks.
3. Choose **Scarica FLAC** for a lossless file. Proxi-Mornye tries Hi-Res Lossless first, then Lossless as needed. Choose **Scarica Dolby Atmos** with Proxi-Mornye to request the immersive format.
4. Confirm when prompted and open **Download** to follow the job.

**Dolby Atmos does not always work.** Availability depends on the catalog, country or storefront, and provider session. Some tracks have no downloadable Atmos version, and some transfers fail the required Atmos file validation. The download can fail or finish partially even when FLAC works for the same track. The preview's availability indicator is only a hint, and the app publishes Atmos files only after validation.

## 6. Follow the queue and enable notifications

1. In **Download**, review active jobs and each track's status. Jobs run on the server while you switch screens.
2. If you see **Download sospesi per …**, wait for the countdown. Eligible jobs can resume automatically when the suspension expires, up to three times. If a job remains stopped, use **Riprova download** when available. Previously saved tracks are kept.
3. Open **Recenti** to see completed downloads recorded by the app.

### Enable and test download notifications

1. Set up the private HTTPS address, set `PROXI_PUSH_ORIGIN`, `PROXI_VAPID_SUBJECT`, and `PROXI_VAPID_KEY_FILE`, and recreate the container. See the [complete ZimaOS example](../README.md#zimaos-https-notifications). Keep the generated VAPID key in AppData when updating the container.
2. Open the configured HTTPS address. On iPhone, launch the installed app from the Home Screen. Go to **Impostazioni → Notifiche su questo dispositivo**, select **Esiti dei download**, and tap **Attiva notifiche**.
3. Allow notifications when prompted. Tap **Invia notifica di prova** to verify delivery on the device.
4. If the origin changes, open the new address, reinstall the app, set up your browser profile again, and repeat the notification setup. The original installation and permissions are scoped to the old origin.

## 7. Settings, theme, and files

- **Theme.** Light and dark colors follow your system preference. Change the appearance in your device settings.
- **Destination.** In **Impostazioni**, select **Destinazione predefinita**. **Cartella nella libreria** is optional and is created beneath the selected music volume.
- **Files.** Downloads live in `Artists/<Artist>/<Album>/` beneath the chosen destination, for example `/music/Artists/Artist/Album/01 - Track.flac`. On ZimaOS, Compose maps `/music` inside the container to `/DATA/Media/Music` on the server.
- **Navidrome.** Configure Navidrome to read the same host music directory. After the download is published, wait for the next scheduled scan or start one from your installation, for example with `navidrome scan` in the Navidrome environment. [Navidrome scan guide](https://navidrome.org/docs/usage/admin/cli/scan/).

<a name="additional-disk"></a>

### Set up an additional music disk on ZimaOS

1. Mount the disk in ZimaOS and choose an existing music folder on that disk. The examples below use `/DATA/EXAMPLE_DISK/Music`. Replace it with the actual host path. For downloads, make sure the container can write to the folder.
2. Create a plain-text file named `.proxi-volume-id` in the music folder on that disk, containing only `music-archive`. This identifier must match the one in Compose. If a marker already exists, confirm its value and reuse it consistently. Create the marker on the mounted disk itself so Proxy-Library can recognize the correct volume.
3. In the existing service's `volumes` list, add the mount shown below, keeping the main music and AppData mounts. Inside the same service's existing `environment` block, replace the empty `PROXI_LIBRARY_STORAGES` array with the example. If you already have additional disks configured, append an entry to the existing JSON array and use a unique ID and container path.

   ```yaml
   environment:
     PROXI_LIBRARY_STORAGES: '[{"id":"music-archive","path":"/music2","writable":true}]'
   volumes:
     - /DATA/Media/Music:/music
     - /DATA/AppData/proxi-library-mornye-ui:/data
     - /DATA/EXAMPLE_DISK/Music:/music2
   ```

   The JSON path `/music2` is the container path, and must match the right-hand side of the mount. For scanning only, use `"writable":false` and append `:ro` to that mount.
4. Recreate the existing container with the edited configuration. Open **Impostazioni → Destinazione predefinita**, choose **music-archive**, and tap **Salva impostazioni**. A scan-only disk is not a download destination. If you use Navidrome, add the same host music folder to its library configuration.

## 8. Update while keeping your data and music

1. Find the Compose file and volume paths used by your existing installation.
2. Run `docker compose pull`, then `docker compose up -d --force-recreate` from the Compose project directory. When specifying the ZimaOS file by hand, use `docker compose -f compose.zimaos.yaml` in both commands.
3. Reopen the app on the same port. A restart alone reuses the installed image. Keep the `/data` and `/music` mounts attached to the same host directories.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| **Verifica Cloudflare richiesta** | Choose **Apri browser virtuale**, complete the check, and return to the app. For Lucida session setup, use **Impostazioni → Sessione lucida.to → Prepara**, then **Apri browser remoto** if offered. |
| **Download sospesi per …** | Wait for the countdown and check **Download**. If automatic retries are exhausted and **Riprova download** is enabled, use it for the missing tracks. |
| **Già presente** or **Presente in parte** | Open the preview and check the status of each track. Select the missing tracks. If you moved the library, make sure the correct music volume is mounted. |
| **Attiva notifiche** is unavailable | Check that you opened the configured private HTTPS address and that the browser supports Web Push. On iPhone, launch the installed app from the Home Screen. |
| A download appears in **Recenti** but not in Navidrome | Check that Navidrome reads the host directory mounted as `/music` or the selected storage volume. Start a scan or wait for the next scheduled scan. |
