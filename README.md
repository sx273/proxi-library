<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/proxi_logo_dark.png">
    <img src="docs/images/proxi_logo.png" alt="Proxy-Library" width="590">
  </picture>
</p>

<h1 align="center">🎵 Proxy-Library</h1>

<p align="center"><strong>A self-hosted music dashboard for discovering releases and organizing your family's downloads.</strong></p>
<p align="center"><strong>Self-hosted · Docker and ZimaOS · Lossless FLAC · Installable PWA</strong></p>

Run Proxy-Library on a trusted home network or privately over Tailscale. Keep the installation off the public internet. The repository is named `proxi-library` and the app is branded **Proxy-Library**. The app interface is currently in Italian.

---

## 📸 Preview

| Store · light theme | Store · dark theme |
| :---: | :---: |
| <img src="docs/images/store_light.jpeg" alt="Store and most-listened artists in the light theme" width="260"> | <img src="docs/images/store_dark.png" alt="Store and most-listened artists in the dark theme" width="260"> |

| Artist page | Artist page with an official logo |
| :---: | :---: |
| <img src="docs/images/artist_page1.png" alt="Artist page with a name, follow button and recent releases" width="260"> | <img src="docs/images/artist_page_2_apple_logo.png" alt="Artist page with an Apple Music artist logo" width="260"> |

---

## ✨ Features

- Browse personalized or random recommendations, the most-listened artists carousel, and recent releases. Search for artists, albums, and tracks.
- Open an artist page and use **Segui** to follow releases. The page shows an official artist logo when available.
- Preview albums and tracks, select what to download, and see check marks for tracks already in the library.
- Follow the download queue, resume eligible jobs automatically after temporary provider suspensions, and get optional download notifications.
- Install Proxy-Library on your phone as a progressive web app.

### 🎧 Downloads and library layout

<p align="center">
  <img src="docs/images/album_page.jpeg" alt="Album preview with track selection, FLAC and Dolby Atmos controls, and library check marks" width="280">
</p>

**FLAC** downloads use the best available lossless quality. **Dolby Atmos** can be requested with Proxi-Mornye, but does not always work. Availability depends on the catalog, country or storefront, and provider session. Some tracks have no downloadable Atmos version, and some files fail Atmos validation. An Atmos download can fail or remain partial even when FLAC works for the same track.

Files are organized under the selected music destination. An optional library subfolder comes before `Artists/`.

```text
/music/
└── Artists/
    └── Artist/
        └── Album/
            ├── 01 - Track.flac
            ├── 02 - Track.flac
            └── 03 - Track.m4a
```

Mount the same host music directory in Navidrome if you want it to scan the downloads.

---

<a name="quick-start"></a>

## 🚀 Quick start

### Docker Compose

1. Clone the branch covered by this guide.

   ```bash
   git clone --branch newEngine-ui https://github.com/sx273/proxi-library.git
   cd proxi-library
   ```

2. Check [compose.yaml](compose.yaml). `MUSIC_LIBRARY_PATH` sets the host music directory and `UI_APP_DATA_PATH` sets the persistent app data directory. They default to `./music` and `./app-data-ui`, mounted as `/music` and `/data` in the container.
3. Pull the published image and start the container.

   ```bash
   docker compose pull
   docker compose up -d
   ```

4. Open `http://SERVER_IP:6068` from your trusted network, or `http://localhost:6068` on the server. Use your configured `UI_APP_PORT` if you changed it.

### ZimaOS

1. Use the ZimaOS **App Store** custom install option to import [compose.zimaos.yaml](compose.zimaos.yaml). [ZimaOS instructions](https://www.zimaspace.com/docs/zimaos/casaos-to-zimaos-migration).
2. Confirm that `/DATA/Media/Music` points to your music library and `/DATA/AppData/proxi-library-mornye-ui` points to persistent app data. Adjust those host paths if needed.
3. Install and open the app from its ZimaOS tile or at `http://ZIMAOS_IP:6070`.

### First launch and updates

1. At **Come ti chiami?**, enter a name and choose **Continua**, or choose **Salta**. The name identifies who requested a download.
2. Open **Impostazioni**, choose **Proxi-Mornye** under **Sorgente di ricerca**, and check **Destinazione predefinita**. Choose **Salva impostazioni**.
3. From the **Store**, search for a release, open it, and select the tracks you want.

To update, run the following from the directory with your installation's Compose file. Keep the existing data and music mounts.

```bash
docker compose pull
docker compose up -d --force-recreate
```

If you use the ZimaOS file directly, add `-f compose.zimaos.yaml` after `docker compose` in both commands. A container restart alone reuses the installed image.

---

## 🔎 Search sources

| Source | When to use it |
| --- | --- |
| **Proxi-Mornye** | Recommended for everyday use. It has a broader catalog, supports FLAC, and can request Dolby Atmos when available. |
| **Amazon (Lucida)** | A working FLAC alternative for releases available on lucida.to. Its catalog is much smaller than Proxi-Mornye's. |

---

## 📖 User guide

Follow the [step-by-step guide](docs/functions.md) for installing the PWA on iPhone or Android, browsing the Store, selecting formats, managing the queue, enabling notifications, and troubleshooting.

---

## 🙌 Credits

Proxi-Mornye uses [Mornye](https://pypi.org/project/mornye/) and its extensions. Amazon (Lucida) uses [lucidadl](https://github.com/Jude-A/lucidadl) to access lucida.to.

---

## ⚖️ Legal disclaimer

Proxy-Library is a personal project provided for illustrative purposes. The project authors assume no responsibility for how it is used. Use the app in accordance with applicable laws, copyright, and the terms of the services you access.

The artists, songs, names, logos, and cover artwork shown in screenshots or examples are unrelated to the project and belong to their respective owners. They are shown solely for illustration and do not imply affiliation, sponsorship, or endorsement.
