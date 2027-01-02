["gesturestart", "gesturechange", "gestureend"].forEach((eventName) => {
  document.addEventListener(
    eventName,
    (e) => {
      e.preventDefault();
    },
    { passive: false }
  );
});

const searchForm = document.querySelector("#searchForm");
const searchInput = document.querySelector("#searchInput");
const dedicatedForm = searchForm.cloneNode(true);
dedicatedForm.id = "catalogSearch";
const catalogInput = dedicatedForm.querySelector("input");
catalogInput.id = "catalogQuery";
catalogInput.placeholder = "Cerca artista, brano o album";
document.querySelector("#searchSlot").replaceWith(dedicatedForm);
const searchButton = dedicatedForm.querySelector(".search-submit");
let pendingSearch;
let screen = "home";
const resultsSection = document.querySelector("#resultsSection");
const resultList = document.querySelector("#resultList");
const settingsDialog = document.querySelector("#settingsDialog");
const confirmDialog = document.querySelector("#confirmDialog");
const toast = document.querySelector("#toast");

const previewAudio = document.querySelector("#previewAudio");
const miniPlayer = document.querySelector("#miniPlayer");
const miniPlayerArt = document.querySelector("#miniPlayerArt");
const miniPlayerTitle = document.querySelector("#miniPlayerTitle");
const miniPlayerArtist = document.querySelector("#miniPlayerArtist");
const miniProgressBar = document.querySelector("#miniProgressBar");
const miniPlayerTime = document.querySelector("#miniPlayerTime");
const miniPlayPause = document.querySelector("#miniPlayPause");
const miniClose = document.querySelector("#miniClose");

let confirmCandidate = null;
let confirmSheetTracks = null;
let confirmSheetItem = null;
let confirmPanelGeneration = 0;
let confirmTrackNumbers = [];
let confirmIsInteractiveAlbum = false;
function atmosProbeLabel(status) {
  return { available: "Atmos rilevato", unavailable: "Atmos probabilmente assente" }[status] || "Atmos non verificato";
}
let confirmPendingFormat = null;
let albumPreviewRequest = null;
let lockedScrollY = 0;
let suppressCarouselClick = false;
let toastTimer = null;
let accessPollTimer = null;
let cloudflarePollTimer = null;
let previousVerificationRequest = null;
let cloudflareModalDismissed = false;
let currentSettings = { service: "amazon", music_folder: "" };
let lastAccessStatus = {
  ready: false,
  running: false,
  vnc_ready: false,
  cloudflare_required: false,
  remote_browser_url: "/vnc/vnc.html?autoconnect=true&resize=scale&path=vnc/websockify",
  status: "idle",
  message: "",
};
const activeJobs = new Set();
const pausedJobs = new Map();
const activeCircuitWaits = new Map();
const jobActions = new Set();
const menuSuspensions = new Map();
const providerNames = {
  "ext:amazon": "Amazon Music", "ext:apple-music": "Apple Music",
  "ext:tidal-web": "TIDAL", "ext:qobuz-web": "Qobuz", "ext:deezer": "Deezer",
};
let suspensionTimer = null;
let suspensionResumeTimer = null;
let suspensionLastResume = -Infinity;
let suspensionGeneration = 0;
let downloadSubmitting = false;

const searchResultMap = new Map();

// Store state
let storeMode = "taste";
let storeArtists = [];
let activeArtistIndex = 0;
let artistAutoTimer = null;
let artistResumeTimer = null;
let artistUserPaused = false;
const storeItemMap = new Map();

// Audio preview state
let currentPreview = null;
const PLAY_ICON_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5z"/></svg>';
const PAUSE_ICON_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7.5 5.5h3.5v13H7.5zM13.5 5.5H17v13h-3.5z"/></svg>';

/** Reveal the Store on the intro's timeline while its requests run in the background. */
function initSplash() {
  window.resetBootScroll?.();
  const overlay = document.querySelector("#splashOverlay");
  const intro = typeof prepareDeviceProfile === "function" && prepareDeviceProfile();
  const finish = () => {
    window.resetBootScroll?.(true);
    overlay?.remove();
    document.documentElement.classList.remove("app-boot");
    document.body.classList.remove("splash-active", "splash-revealing");
    document.body.classList.add("cards-reveal-ready");
    if (intro) intro();
  };

  clearTimeout(window.splashWatchdog);
  if (!overlay || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    finish();
  } else {
    document.body.classList.add("splash-active");
    setTimeout(() => {
      window.resetBootScroll?.();
      document.documentElement.classList.remove("app-boot");
      document.body.classList.add("splash-revealing", "cards-reveal-ready");
      overlay.classList.add("is-leaving");
      setTimeout(finish, 820);
    }, 4800);
  }

  // Fetch Inter independently of the first paint and app initialization.
  const font = document.createElement("link");
  font.rel = "stylesheet";
  font.media = "print";
  font.href = "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap";
  font.onload = () => { font.media = "all"; };
  document.head.append(font);
}

async function request(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = payload.detail;
    const message = typeof detail === "string" ? detail : detail?.message;
    const error = new Error(message || `Richiesta non riuscita (${response.status}).`);
    error.detail = detail;
    error.status = response.status;
    throw error;
  }
  return payload;
}

/** Show a short, accessible status message near the bottom of the page. */
function showToast(message) {
  toast.textContent = message;
  toast.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove("visible"), 3600);
}

/** Escape provider text before placing it into the dashboard's HTML. */
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

/** Render an artwork image with a musical fallback if no cover is available. */
function artworkMarkup(url, alt = "") {
  const image = url
    ? `<img class="artwork-image" src="/api/artwork?url=${encodeURIComponent(url)}" alt="${escapeHtml(alt)}" loading="lazy" decoding="async"><span class="artwork-fallback" aria-hidden="true" hidden>♫</span>`
    : '<span class="artwork-fallback" aria-hidden="true">♫</span>';
  return `<span class="artwork-frame">${image}</span>`;
}

/** Replace an image that fails to load with the matching fallback. */
function handleArtworkFailure(event) {
  if (!event.target.matches(".artwork-image")) return;
  event.target.hidden = true;
  const fallback = event.target.nextElementSibling;
  if (fallback) fallback.hidden = false;
}

/** Translate the repository's provider identifiers into dashboard labels. */
function serviceName(service) {
  return ({ amazon: "Amazon (Lucida)", "proxi-mornye": "Proxi-Mornye" })[service] || service;
}

/** Sync the quick source pills in the search bar with the active provider. */
function syncSourcePills(service) {
  document.querySelectorAll(".source-pill").forEach((pill) => {
    pill.classList.toggle("is-active", pill.dataset.service === service);
  });
}

/** Sync search placeholder, verified chip, source pills, and topbar with the active source. */
function syncSourceUI(service) {
  const isMornye = service === "proxi-mornye";
  const activeServiceEl = document.querySelector("#activeService");
  if (activeServiceEl) activeServiceEl.textContent = serviceName(service);
  const serviceSelectEl = document.querySelector("#serviceSelect");
  if (serviceSelectEl) serviceSelectEl.value = service;
  if (searchInput) {
    searchInput.placeholder = "Cerca artista, brano o album";
  }
  const verifiedChip = document.querySelector("#verifiedSourceChip");
  if (verifiedChip) {
    verifiedChip.textContent = isMornye ? "Verificati su Proxi-Mornye" : "Verificati su lucida.to";
  }
  syncSourcePills(service);
  applyAccessState(lastAccessStatus);
}

/** Clear active search results when switching provider. */
function clearSearchResultsUI() {
  pendingSearch?.abort();
  clearSearchedArtists();
  resultsSection.hidden = true;
  resultList.innerHTML = "";
  searchResultMap.clear();
}

/** Load the configured provider and destination into the page and dialog. */
async function loadSettings() {
  applySettings(await request("/api/settings"));
}

function applySettings(settings) {
  currentSettings = settings;
  document.querySelector("#musicFolder").value = settings.music_folder;
  const storage = document.querySelector("#storageDefault");
  fillStorageOptions(storage);
  storage.value = settings.storage || "music";
  const selected = settings.storages?.find(item => item.id === storage.value);
  document.querySelector("#musicRootLabel").textContent = selected?.path || settings.music_root;
  document.querySelector("#folderCaption").textContent = settings.music_directory;
  syncSourceUI(settings.service);
}

function fillStorageOptions(select) {
  const options = [];
  for (const storage of currentSettings.storages || []) {
    if (!storage.writable) continue;
    const option = new Option(storage.online ? storage.id : `${storage.id} (offline)`, storage.id);
    options.push(option);
  }
  options.push(new Option("Automatico · più spazio libero", "auto"));
  select.replaceChildren(...options);
}

/** Switch provider directly from the search bar source pills. */
async function switchSource(service) {
  if (!service || service === currentSettings.service) return;
  try {
    const updated = await request("/api/settings", {
      method: "PUT",
      body: JSON.stringify({
        service,
        music_folder: currentSettings.music_folder || "",
      }),
    });
    currentSettings = updated;
    clearSearchResultsUI();
    syncSourceUI(updated.service);
    loadStoreDiscover({ refresh: true });
    loadAccessStatus();
    showToast(`Sorgente impostata su ${serviceName(updated.service)}.`);
  } catch (error) {
    showToast(error.message);
  }
}

/** Build a dynamic noVNC URL matching the active host, port, and protocol. */
function buildRemoteBrowserUrl() {
  const isHttps = window.location.protocol === "https:";
  const port = window.location.port || (isHttps ? "443" : "80");
  const params = new URLSearchParams({
    host: window.location.hostname,
    port,
    encrypt: isHttps ? "1" : "0",
    autoconnect: "true",
    resize: "scale",
    path: "vnc/websockify",
  });
  return `/vnc/vnc.html?${params.toString()}`;
}

/** Keep all remote browser buttons pointed at the active host and port. */
function syncRemoteBrowserLinks(overrideUrl = "") {
  const url = overrideUrl || buildRemoteBrowserUrl();
  document
    .querySelectorAll("#topbarRemoteLink, #bannerRemoteLink, #openRemoteBrowser, #cloudflareModalLink")
    .forEach((link) => {
      link.setAttribute("href", url);
    });
}

function clearCloudflarePoll() {
  clearTimeout(cloudflarePollTimer);
  cloudflarePollTimer = null;
}

function scheduleCloudflarePoll() {
  if (cloudflarePollTimer) return;
  cloudflarePollTimer = setTimeout(async () => {
    cloudflarePollTimer = null;
    await loadAccessStatus();
  }, 1500);
}

/** Update topbar, banner, and modal controls from /api/session-status state. */
function applyAccessState(status) {
  if (status.browser_snapshot < lastAccessStatus.browser_snapshot) {
    status = {
      ...status,
      browser_snapshot: lastAccessStatus.browser_snapshot,
      vnc_ready: lastAccessStatus.vnc_ready,
      cloudflare_required: lastAccessStatus.cloudflare_required,
      running: lastAccessStatus.running,
      remote_browser_url: lastAccessStatus.remote_browser_url,
    };
  }
  lastAccessStatus = { ...lastAccessStatus, ...status };
  const indicator = document.querySelector("#accessIndicator");
  const label = document.querySelector("#accessLabel");
  const topbarPrepareBtn = document.querySelector("#topbarPrepareBtn");
  const topbarRemoteLink = document.querySelector("#topbarRemoteLink");
  const banner = document.querySelector("#sessionBanner");
  const bannerTitle = document.querySelector("#sessionBannerTitle");
  const bannerText = document.querySelector("#sessionBannerText");
  const bannerPrepareBtn = document.querySelector("#bannerPrepareBtn");
  const bannerRemoteLink = document.querySelector("#bannerRemoteLink");

  const isMornye = currentSettings.service === "proxi-mornye";
  const cloudflareRequired = Boolean(status.running && status.cloudflare_required && status.vnc_ready);
  const remoteUrl =
    status.remote_browser_url || "/vnc/vnc.html?autoconnect=true&resize=scale&path=vnc/websockify";
  if (cloudflareRequired) scheduleCloudflarePoll();
  else clearCloudflarePoll();
  syncRemoteBrowserLinks(cloudflareRequired ? remoteUrl : "");

  const cloudflareModal = document.querySelector("#cloudflare-modal");
  const cloudflareModalLink = document.querySelector("#cloudflareModalLink");
  const verificationRequest = cloudflareRequired ? "lucida" : null;
  if (verificationRequest !== previousVerificationRequest) {
    cloudflareModalDismissed = false;
    previousVerificationRequest = verificationRequest;
  }
  if (cloudflareRequired && cloudflareModalLink) {
    cloudflareModalLink.setAttribute("href", remoteUrl);
  }
  if (cloudflareModal) {
    const visible = cloudflareRequired && !cloudflareModalDismissed;
    if (visible && !cloudflareModal.open) {
      cloudflareModal.hidden = false;
      cloudflareModal.showModal?.();
    } else if (!visible) {
      if (cloudflareModal.open) cloudflareModal.close?.();
      cloudflareModal.hidden = true;
    }
  }

  if (cloudflareRequired) {
    indicator.classList.remove("ready", "error");
    indicator.classList.add("pending");
    label.textContent = "Verifica Cloudflare";
    topbarPrepareBtn.hidden = isMornye || Boolean(status.ready || status.running);
    topbarRemoteLink.hidden = false;

    banner.hidden = false;
    if (bannerTitle) bannerTitle.textContent = "Verifica Cloudflare richiesta";
    bannerText.textContent = "Completa la verifica Cloudflare nel browser remoto per continuare.";
    bannerPrepareBtn.hidden = isMornye;
    bannerPrepareBtn.disabled = Boolean(status.running);
    bannerPrepareBtn.textContent = status.running ? "Attendi..." : "Prepara sessione";
    bannerRemoteLink.hidden = false;
    renderPrepareState(status);
    return;
  }

  if (bannerTitle) bannerTitle.textContent = "Sessione lucida.to non pronta";
  if (bannerPrepareBtn) bannerPrepareBtn.hidden = false;

  if (isMornye) {
    indicator.classList.add("ready");
    indicator.classList.remove("pending", "error");
    label.textContent = "Proxi-Mornye pronto";
    topbarPrepareBtn.hidden = true;
    topbarRemoteLink.hidden = !status.vnc_ready;
    banner.hidden = true;
    renderPrepareState(status);
    return;
  }

  const isReady = Boolean(status.ready);
  indicator.classList.toggle("ready", isReady);
  indicator.classList.toggle("pending", !isReady);
  indicator.classList.toggle("error", !isReady && status.status === "error");

  if (status.running) {
    label.textContent = "Preparazione...";
  } else {
    label.textContent = isReady ? "Sessione pronta" : "Preparazione richiesta";
  }

  topbarPrepareBtn.hidden = Boolean(status.ready || status.running);
  topbarRemoteLink.hidden = !status.vnc_ready;

  const showBanner = !status.ready || status.running || status.vnc_ready;
  banner.hidden = !showBanner;
  if (showBanner) {
    bannerText.textContent =
      status.message ||
      "Prepara la sessione lucida.to per visualizzare e scaricare brani dallo Store.";
    bannerPrepareBtn.disabled = Boolean(status.running);
    bannerPrepareBtn.textContent = status.running ? "Attendi..." : "Prepara sessione";
    bannerRemoteLink.hidden = !status.vnc_ready;
  }

  renderPrepareState(status);
}

function renderLibraryProgress(scan) {
  const panel = document.querySelector("#libraryProgress");
  const state = scan?.state || "idle";
  panel.dataset.state = state;
  panel.setAttribute("aria-hidden", String(state === "idle"));
  const progress = panel.querySelector('[role="progressbar"]');
  const label = panel.querySelector(".library-progress-label");
  if (state === "idle") return;
  if (state === "error") {
    label.textContent = "Indice libreria da verificare";
    return;
  }
  const knownTotal = Number.isFinite(scan.total) && scan.total > 0;
  const percent = knownTotal ? Math.min(100, Math.floor(100 * scan.processed / scan.total)) : null;
  if (knownTotal) progress.setAttribute("aria-valuenow", String(percent));
  else progress.removeAttribute("aria-valuenow");
  progress.style.setProperty("--library-progress", (percent ?? 0) + "%");
  const count = scan.processed > 0 ? ` · ${scan.processed.toLocaleString("it-IT")} file elaborati` : "";
  label.textContent = "Indicizzazione libreria…" + (knownTotal ? ` ${percent}%` : "") + count;
}

/** Reflect the persisted lucidadl browser-session state in the header and banner. */
async function loadAccessStatus() {
  if (navigator.onLine === false) {
    applyAccessState({
      ready: false,
      running: false,
      vnc_ready: false,
      cloudflare_required: false,
      status: "error",
      message: "Connessione offline: verifica la rete.",
    });
    return;
  }
  try {
    const status = await request("/api/session-status");
    applyAccessState(status);
    if (status.library_revision) libraryRevision = status.library_revision;
    renderLibraryProgress(status.library_scan);
    void refreshVisibleOwnership();
  } catch {
    applyAccessState({
      ready: false,
      running: false,
      vnc_ready: false,
      cloudflare_required: false,
      status: "error",
      message: "Impossibile verificare lo stato della sessione.",
    });
  }
}

/** ---------- Audio Preview Mini-Player (30s Deezer) ---------- */
function formatSeconds(sec) {
  const s = Math.max(0, Math.round(sec));
  const m = Math.floor(s / 60);
  const rem = String(s % 60).padStart(2, "0");
  return `${m}:${rem}`;
}

function syncPlayButtonsUI() {
  const playing = currentPreview && !previewAudio.paused && !previewAudio.ended;
  const activeKey = currentPreview ? currentPreview.key : "";

  document.querySelectorAll("[data-preview-key]").forEach((button) => {
    const isThis = activeKey && button.dataset.previewKey === activeKey && playing;
    button.classList.toggle("is-playing", Boolean(isThis));
    button.innerHTML = isThis ? PAUSE_ICON_SVG : PLAY_ICON_SVG;
  });

  miniPlayPause.innerHTML = playing ? PAUSE_ICON_SVG : PLAY_ICON_SVG;
  if ("mediaSession" in navigator && currentPreview) {
    try {
      navigator.mediaSession.playbackState = playing ? "playing" : "paused";
    } catch {
      // Ignore unsupported playback states.
    }
  }
}

function updateMediaSession(preview) {
  if (!("mediaSession" in navigator) || !preview) return;
  const artUrl = preview.artwork_url
    ? new URL(`/api/artwork?url=${encodeURIComponent(preview.artwork_url)}`, window.location.origin).href
    : "";
  try {
    navigator.mediaSession.metadata = new MediaMetadata({
      title: preview.title || "Anteprima",
      artist: preview.artist || "Proxi Library",
      artwork: artUrl ? [{ src: artUrl, sizes: "512x512", type: "image/jpeg" }] : [],
    });
    navigator.mediaSession.playbackState = "playing";
    navigator.mediaSession.setActionHandler("play", () => {
      if (currentPreview) playCurrentPreview(currentPreview);
    });
    navigator.mediaSession.setActionHandler("pause", () => {
      previewAudio.pause();
    });
  } catch {
    // Ignore unsupported MediaSession environments
  }
}

function stopAudioPreview() {
  currentPreview?.controller.abort();
  currentPreview = null;
  previewAudio.pause();
  previewAudio.removeAttribute("src");
  previewAudio.load();
  miniPlayer.hidden = true;
  miniProgressBar.style.width = "0%";
  miniPlayerTime.textContent = "0:30";
  if ("mediaSession" in navigator) {
    try {
      navigator.mediaSession.playbackState = "none";
    } catch {
      // Ignore
    }
  }
  syncPlayButtonsUI();
}

function playCurrentPreview(preview) {
  previewAudio.play().catch((error) => handlePreviewError(preview, error));
}

async function handlePreviewError(preview, error) {
  if (currentPreview !== preview || error?.name === "AbortError" || preview.checkingError) return;
  if (error?.name === "NotAllowedError") {
    showToast("Riproduzione bloccata dal browser. Tocca Play per riprovare.");
    syncPlayButtonsUI();
    return;
  }
  console.warn("Preview player", { name: error?.name, mediaCode: previewAudio.error?.code || 0 });
  preview.checkingError = true;
  let unavailable = false;
  try {
    const response = await fetch(preview.source, {
      method: "HEAD", signal: preview.controller.signal,
    });
    console.warn("Preview proxy diagnostic", { status: response.status });
    unavailable = response.status === 404;
  } catch {
    // Network failures are distinct from a missing public preview.
  }
  if (currentPreview !== preview || preview.controller.signal.aborted) return;
  showToast(unavailable ? "Anteprima Deezer non disponibile per questo brano."
    : "Impossibile riprodurre l’anteprima Deezer.");
  stopAudioPreview();
}

function toggleAudioPreview(track) {
  const key = track.key || `${track.title}::${track.artist}`;
  if (currentPreview?.key === key) {
    if (previewAudio.paused) playCurrentPreview(currentPreview);
    else previewAudio.pause();
    syncPlayButtonsUI();
    return;
  }

  currentPreview?.controller.abort();
  previewAudio.pause();
  const params = new URLSearchParams({ title: track.title || "", artist: track.artist || "", v: "2" });
  const ref = track.navigation?.ref;
  if (ref?.catalog === "deezer" && ref.id) params.set("deezer_id", ref.id);
  const source = new URL(`/api/preview-audio/stream?${params}`, window.location.origin).href;
  const preview = {
    key, source, controller: new AbortController(),
    title: track.title || "Anteprima", artist: track.artist || "",
    navigation: track.navigation,
    artwork_url: track.artwork_url || "",
  };
  currentPreview = preview;
  previewAudio.src = source;
  playCurrentPreview(preview);

  miniPlayerArt.innerHTML = artworkMarkup(preview.artwork_url, preview.title);
  miniPlayerTitle.textContent = preview.title;
  miniPlayerArtist.innerHTML = musicArtistsMarkup(preview) || "Anteprima 30s";
  miniProgressBar.style.width = "0%";
  miniPlayerTime.textContent = "0:30";
  miniPlayer.hidden = false;
  updateMediaSession(preview);
  syncPlayButtonsUI();
}

/** ---------- Store: Artists Carousel & Ultime uscite ---------- */
function getCardPosition(index, activeIndex, total) {
  if (total <= 1) return "active";
  if (index === activeIndex) return "active";
  const prevIdx = (activeIndex - 1 + total) % total;
  const nextIdx = (activeIndex + 1) % total;
  if (index === prevIdx) return "prev";
  if (index === nextIdx) return "next";
  const diff = (index - activeIndex + total) % total;
  return diff > total / 2 ? "far-prev" : "far-next";
}

function getSignedSlotOffset(index, activeIndex, total) {
  if (total <= 1) return 0;
  const pos = getCardPosition(index, activeIndex, total);
  if (pos === "active") return 0;
  if (pos === "prev") return -1;
  if (pos === "next") return 1;
  let diff = index - activeIndex;
  if (diff > total / 2) diff -= total;
  if (diff < -total / 2) diff += total;
  return diff;
}

const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const artworkPalette = new Map();

function sampleArtwork(image) {
  if (!image?.naturalWidth) return null;
  if (artworkPalette.has(image.src)) return artworkPalette.get(image.src);
  try {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 16;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(image, 0, 0, 16, 16);
    const pixels = ctx.getImageData(0, 0, 16, 16).data;
    const bins = new Map();
    const base = [0, 0, 0];
    let count = 0;
    for (let i = 0; i < pixels.length; i += 4) {
      const [r,g,b,a] = pixels.subarray(i, i + 4);
      if (a < 128) continue;
      const weight = i >= 672 ? 3 : 1;
      count += weight;
      base[0] += r * weight;
      base[1] += g * weight;
      base[2] += b * weight;
      const chroma = Math.max(r,g,b) - Math.min(r,g,b);
      if (chroma < 28) continue;
      const key = (r >> 6) * 16 + (g >> 6) * 4 + (b >> 6);
      const bin = bins.get(key) || { score: 0, color: [r,g,b], sum: [0,0,0], weight: 0 };
      bin.score += chroma * weight;
      bin.weight += weight;
      bin.sum[0] += r * weight;
      bin.sum[1] += g * weight;
      bin.sum[2] += b * weight;
      bins.set(key, bin);
    }
    if (!count) return null;
    const dominant = [...bins.values()].sort((a,b) => b.score - a.score)[0];
    const rgb = values => "rgb(" + values.map(Math.round).join(" ") + ")";
    const hue = dominant ? dominant.sum.map(value => value / dominant.weight)
      : base.map(value => value / count);
    // Keep channel ratios and limit exposure only when the artwork needs it.
    const neutral = dominant ? Math.min(...hue) * .14 : 0;
    const pigment = hue.map(value => value - neutral);
    const peak = Math.max(...pigment);
    const color = peak > 0 ? pigment.map(value => value * Math.max(1, 42 / peak)) : [34,34,34];
    const luminance = ([r,g,b], scale) => {
      const linear = value => {
        const channel = value * scale / 255;
        return channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4;
      };
      return .2126 * linear(r) + .7152 * linear(g) + .0722 * linear(b);
    };
    let exposure = 1;
    if (luminance(color, exposure) > .114) {
      let low = 0;
      let high = 1;
      for (let step = 0; step < 8; step++) {
        const middle = (low + high) / 2;
        if (luminance(color, middle) <= .114) low = middle;
        else high = middle;
      }
      exposure = low;
    }
    const palette = {
      accent: dominant ? rgb(dominant.color) : null,
      shade: rgb(color.map(value => value * exposure)),
      base: rgb(color.map(value => value * exposure * .83)),
    };
    if (artworkPalette.size >= 48) artworkPalette.delete(artworkPalette.keys().next().value);
    artworkPalette.set(image.src, palette);
    return palette;
  } catch {
    return null;
  }
}

function whenLoaded(image, callback) {
  if (!image) return;
  if (image.complete) callback();
  else image.addEventListener("load", callback, { once: true });
}

function lightArtist(stage) {
  const active = stage.querySelector('[data-pos="active"]');
  stage.querySelectorAll(".artist-card").forEach(card => {
    card.tabIndex = Math.abs(Number(card.dataset.slotOffset)) <= 1 ? 0 : -1;
  });
  const image = active?.querySelector("img");
  const reflection = stage.querySelector(".artist-reflection");
  if (reflection) reflection.style.backgroundImage = "none";
  const lights = stage.parentElement.querySelectorAll(".artist-light i");
  const next = lights[0].classList.contains("lit") ? lights[1] : lights[0];
  if (!image) lights.forEach(light => light.classList.remove("lit"));
  whenLoaded(image, () => {
    if (!image.naturalWidth || !active.isConnected || active.dataset.pos !== "active") return;
    if (reflection) reflection.style.backgroundImage = 'url("' + image.src + '")';
    const accent = sampleArtwork(image)?.accent || "#ff305a";
    next.style.setProperty("--light", accent);
    active.style.setProperty("--portrait-light", accent);
    lights.forEach(light => light.classList.toggle("lit", light === next));
  });
}

function renderArtistCarousel() {
  const stage = document.querySelector("#artistStage");
  if (!storeArtists.length) {
    stage.innerHTML = '<p class="empty-state">Nessun artista trovato nella libreria.</p>';
    return;
  }
  const total = storeArtists.length;
  stage.innerHTML = storeArtists
    .map((artist, index) => {
      const pos = getCardPosition(index, activeArtistIndex, total);
      const slotOffset = getSignedSlotOffset(index, activeArtistIndex, total);
      const subtitle = artist.track_count > 0 ? `${artist.track_count} brani in libreria` : "Artista consigliato";
      return `<button class="artist-card" type="button" data-artist-index="${index}" data-slot-offset="${slotOffset}" data-pos="${pos}" aria-label="${escapeHtml(artist.name)}">
        ${artworkMarkup(artist.picture_url, artist.name)}
        <div class="artist-card-overlay">
          <strong>${escapeHtml(artist.name)}</strong>
          <span>${escapeHtml(subtitle)}</span>
        </div>
      </button>`;
    })
    .join("");
  stage.insertAdjacentHTML("beforeend", '<span class="artist-reflection" aria-hidden="true"></span>');
  lightArtist(stage);
}

function updateArtistPositionsOnly() {
  const stage = document.querySelector("#artistStage");
  if (!stage || !storeArtists.length) return;
  const cards = stage.querySelectorAll(".artist-card");
  if (cards.length !== storeArtists.length) {
    renderArtistCarousel();
    return;
  }
  const total = storeArtists.length;
  cards.forEach((card) => {
    const index = Number(card.dataset.artistIndex);
    card.dataset.pos = getCardPosition(index, activeArtistIndex, total);
    card.dataset.slotOffset = String(getSignedSlotOffset(index, activeArtistIndex, total));
  });
  lightArtist(stage);
}

function applyArtistReleasesPayload(artistName, payload) {
  const grid = document.querySelector("#latestReleasesGrid");
  document.querySelector("#latestArtistName").textContent = artistName;
  if (!payload.lucida_ready) {
    grid.innerHTML = '<p class="empty-state">Prepara la sessione lucida.to per caricare le ultime uscite.</p>';
    return;
  }
  const items = payload.releases || [];
  if (!items.length) {
    grid.innerHTML = '<p class="empty-state">Nessuna uscita trovata su questa sorgente.</p>';
    return;
  }
  items.forEach((item) => storeItemMap.set(item.id, item));
  grid.innerHTML = items.map(storeCardMarkup).join("");
  syncPlayButtonsUI();
}

function selectArtist(index, { fetchReleases = true } = {}) {
  if (!storeArtists.length) return;
  const total = storeArtists.length;
  const targetIndex = ((index % total) + total) % total;
  activeArtistIndex = targetIndex;
  updateArtistPositionsOnly();
  if (fetchReleases) loadStoreSection("latest");
}

function pauseArtistCarousel() {
  artistUserPaused = true;
  clearInterval(artistAutoTimer);
  artistAutoTimer = null;
  clearTimeout(artistResumeTimer);
  artistResumeTimer = null;
}

function scheduleResumeArtistCarousel(delayMs = 3200) {
  clearTimeout(artistResumeTimer);
  artistResumeTimer = setTimeout(() => {
    artistUserPaused = false;
    startArtistAutoAdvance();
  }, delayMs);
}

function startArtistAutoAdvance() {
  const canRotate = storeVisible("carousel") && !reducedMotion.matches && !artistUserPaused && storeArtists.length > 1;
  if (!canRotate) {
    clearInterval(artistAutoTimer);
    artistAutoTimer = null;
  } else if (artistAutoTimer === null) {
    artistAutoTimer = setInterval(() => {
      if (storeVisible("carousel")) selectArtist(activeArtistIndex + 1);
    }, 4500);
  }
}

/** ---------- Store Cards, Consigliati per te (3x6) & Brani casuali ---------- */
function isOwned(item) {
  return item.ownership ? ["present", "complete"].includes(item.ownership.status) : Boolean(item.already_downloaded);
}

function ownershipMark(item) {
  if (item.ownership?.status === "partial") return '<span class="ownership-mark ownership-partial" role="img" aria-label="Presente in parte">✓</span>';
  if (!isOwned(item)) return "";
  const atmos = item.ownership?.formats?.includes("atmos");
  return `<span class="ownership-mark" role="img" aria-label="${atmos ? "Già presente in Dolby Atmos" : "Già presente"}"><span class="ownership-check" aria-hidden="true">✓</span>${atmos ? '<span class="ownership-dolby" aria-hidden="true"></span>' : ""}</span>`;
}

function storeOwnershipAction(item, card) {
  if (isOwned(item)) return ownershipMark(item);
  return `${ownershipMark(item)}<button class="${card ? "card-quick-add" : "row-add-btn"}" type="button" data-action="quick-add" data-item-id="${escapeHtml(item.id)}" aria-label="Scarica ${escapeHtml(item.title)}" title="Scarica">+</button>`;
}

let libraryRevision;
let ownershipUpdating = false;
let ownershipRefreshPending = false;
const ownershipRevisions = new WeakMap();
const ownershipRetryAt = new WeakMap();

function applyCandidateOwnership(id, ownership) {
  if (!ownership) return;
  for (const map of [storeItemMap, searchResultMap]) {
    const item = map.get(id);
    if (item) item.ownership = ownership;
  }
  if (!id) return;
  const key = CSS.escape(id);
  for (const row of document.querySelectorAll(`.store-card[data-item-id="${key}"], .random-track-row[data-item-id="${key}"], .result-row[data-candidate="${key}"]`)) {
    const item = storeItemMap.get(id) || searchResultMap.get(id);
    if (!item) continue;
    const card = row.classList.contains("store-card");
    const slot = row.querySelector("[data-ownership]");
    if (card) row.classList.toggle("is-downloaded", isOwned(item));
    if (row.dataset.candidate) {
      slot.innerHTML = ownershipMark(item);
      row.querySelector(".preview-button").textContent = isOwned(item) ? "Dettagli" : "Apri";
    } else {
      slot.innerHTML = storeOwnershipAction(item, card);
    }
  }
}

async function refreshVisibleOwnership() {
  if (!libraryRevision || document.hidden) return;
  if (ownershipUpdating) {
    ownershipRefreshPending = true;
    return;
  }
  const revision = libraryRevision;
  const targets = [];
  if (confirmDialog.open && confirmSheetItem && confirmSheetTracks) {
    const panel = confirmSheetItem;
    targets.push({ item: panel, apply: item => {
      if (confirmSheetItem !== panel) return;
      confirmDialog.querySelector("#confirmOwnership").innerHTML = ownershipMark(item);
      confirmDialog.dataset.allOwned = String(isOwned(item));
      applyCandidateOwnership(item.id, item.ownership);
    } });
    for (const track of confirmSheetTracks) {
      targets.push({ item: track, sheetCandidate: confirmCandidate, apply: item => {
        if (confirmSheetItem === panel) paintSheetTrackOwnership(item);
      } });
    }
  } else if (screen === "home" && storeUncovered()) {
    const seen = new Set();
    for (const [section, [, selector]] of Object.entries(storeSections)) {
      if (!storeVisible(section)) continue;
      for (const row of document.querySelector(selector).querySelectorAll(".store-card[data-item-id], .random-track-row[data-item-id]")) {
        const { itemId } = row.dataset;
        const item = storeItemMap.get(itemId);
        if (!item || seen.has(itemId)) continue;
        seen.add(itemId);
        targets.push({ item, apply: value => applyCandidateOwnership(value.id, value.ownership) });
      }
    }
  } else if (screen === "artist-page") {
    targets.push(...artistOwnershipVisible);
  } else if (screen === "search") {
    for (const item of searchResultMap.values()) {
      targets.push({ item, apply: value => applyCandidateOwnership(value.id, value.ownership) });
    }
  } else if (screen === "history") {
    recentSearches.forEach((item, index) => {
      targets.push({ item, apply: value => {
        if (recentSearches[index] === value) {
          const slot = historyList.querySelector(`[data-open="${index}"]`)?.parentElement.querySelector("[data-ownership]");
          if (slot) slot.innerHTML = ownershipMark(value);
        }
      } });
    });
  }
  const now = Date.now();
  const pending = targets.filter(({ item }) => {
    if (ownershipRevisions.get(item) !== revision) return true;
    const retry = ownershipRetryAt.get(item);
    return retry && retry <= now;
  });
  if (!pending.length) return;
  ownershipUpdating = true;
  try {
    for (let offset = 0; offset < pending.length; offset += 30) {
      if (document.hidden || libraryRevision !== revision) break;
      const batch = pending.slice(offset, offset + 30);
      const payload = await request("/api/library/ownership", {
        method: "POST",
        body: JSON.stringify(batch.map(({ item, sheetCandidate }) => ({
          ...(sheetCandidate ? { sheet_candidate: sheetCandidate, sheet_track: item.number } : {}),
          ...item.identity, id: item.id, title: item.title, artist: item.artist,
          album: item.album, kind: item.kind, service: item.service || currentSettings.service,
          ...Object.fromEntries(["isrc", "musicbrainz_recording_id", "musicbrainz_release_id", "catalog",
            "barcode", "duration_ms", "album_artist", "disc_number", "track_number", "explicit"]
            .filter(key => item[key] !== undefined).map(key => [key, item[key]])),
        }))),
      });
      if (libraryRevision !== revision) break;
      batch.forEach(({ item, apply }, index) => {
        const match = payload.ownership[index];
        if (!match || match.reason === "index_unavailable") return;
        ownershipRevisions.set(item, revision);
        if (["unknown", "uncertain"].includes(match.status)) {
          ownershipRetryAt.set(item, Date.now() + 30000);
          if (isOwned(item)) return;
        } else {
          ownershipRetryAt.delete(item);
        }
        item.ownership = match;
        apply(item);
      });
      if (confirmDialog.open && confirmSheetTracks) syncModalTrackSelection(confirmDialog.dataset.allOwned === "true");
    }
  } catch {
    // Keep the last confirmed state while the index is temporarily unavailable.
  } finally {
    ownershipUpdating = false;
    if (ownershipRefreshPending) {
      ownershipRefreshPending = false;
      void refreshVisibleOwnership();
    }
  }
}

function storeCardMarkup(item) {
  const isTrack = item.kind === "track";
  const badge = isTrack ? "Brano" : "Album";
  const previewKey = `store:${item.id}`;
  const isDownloaded = isOwned(item);
  const playBtn = isTrack
    ? `<button class="card-play-btn" type="button" data-action="play" data-item-id="${escapeHtml(item.id)}" data-preview-key="${escapeHtml(previewKey)}" aria-label="Anteprima ${escapeHtml(item.title)}">${PLAY_ICON_SVG}</button>`
    : "";
  return `<article class="store-card${isDownloaded ? " is-downloaded" : ""}" data-item-id="${escapeHtml(item.id)}">
    <div class="store-card-media" data-action="inspect" data-item-id="${escapeHtml(item.id)}">
      ${artworkMarkup(item.artwork_url, item.title)}
      <span class="store-card-kind">${badge}</span>
      <span class="card-ownership" data-ownership>${storeOwnershipAction(item, true)}</span>
      ${playBtn}
    </div>
    <div class="store-card-body">
      <button type="button" class="store-card-title music-link" data-action="inspect" data-item-id="${escapeHtml(item.id)}">${escapeHtml(item.title)}</button>
      <span class="store-card-artist">${musicArtistsMarkup(item)}</span>
    </div>
  </article>`;
}

function renderRecommended(items) {
  const pagesEl = document.querySelector("#recommendedPages");
  const dotsEl = document.querySelector("#recommendedDots");
  if (!items.length) {
    pagesEl.innerHTML =
      currentSettings.service === "proxi-mornye"
        ? '<p class="empty-state">Nessun elemento disponibile su Proxi-Mornye al momento.</p>'
        : '<p class="empty-state">Nessun elemento disponibile su lucida.to al momento.</p>';
    dotsEl.innerHTML = "";
    return;
  }
  items.forEach((item) => storeItemMap.set(item.id, item));
  const pages = [];
  for (let i = 0; i < Math.min(items.length, 18); i += 6) {
    pages.push(items.slice(i, i + 6));
  }
  const scroller = document.querySelector("#recommendedScroller");
  const scrollLeft = scroller.scrollLeft;
  pagesEl.innerHTML = pages
    .map(
      (chunk) =>
        `<div class="recommended-page">${chunk.map(storeCardMarkup).join("")}</div>`
    )
    .join("");

  dotsEl.innerHTML = pages
    .map(
      (_, idx) =>
        `<button class="page-dot ${idx === 0 ? "is-active" : ""}" type="button" data-page="${idx}" aria-label="Pagina ${idx + 1}"></button>`
    )
    .join("");
  scroller.scrollLeft = scrollLeft;
  const page = Math.min(pages.length - 1, Math.round(scroller.scrollLeft / (scroller.clientWidth || 1)));
  dotsEl.querySelectorAll(".page-dot").forEach((dot, idx) => dot.classList.toggle("is-active", idx === page));
}

function renderRandomTracks(items) {
  const list = document.querySelector("#randomTracksList");
  if (!items.length) {
    list.innerHTML = '<p class="empty-state">Nessun brano extra trovato al momento.</p>';
    return;
  }
  items.forEach((item) => storeItemMap.set(item.id, item));
  list.innerHTML = items
    .map((item) => {
      const previewKey = `store:${item.id}`;
      return `<article class="random-track-row" data-item-id="${escapeHtml(item.id)}">
        ${artworkMarkup(item.artwork_url, item.title)}
        <div class="track-row-meta">
          <p class="track-row-title"><button type="button" class="music-link" data-action="inspect" data-item-id="${escapeHtml(item.id)}">${escapeHtml(item.title)}</button></p>
          <p class="track-row-artist">${musicArtistsMarkup(item)}${item.album ? ` · ${escapeHtml(item.album)}` : ""}</p>
        </div>
        <button class="row-play-btn" type="button" data-action="play" data-item-id="${escapeHtml(item.id)}" data-preview-key="${escapeHtml(previewKey)}" aria-label="Anteprima ${escapeHtml(item.title)}">${PLAY_ICON_SVG}</button>
        <span class="row-ownership" data-ownership>${storeOwnershipAction(item, false)}</span>
      </article>`;
    })
    .join("");
}

const storeSections = {
  artists: ["#storeArtistsSection", "#artistStage"],
  latest: ["#latestReleasesSection", "#latestReleasesGrid"],
  recommended: ["#recommendedSection", "#recommendedPages"],
  random: ["#randomTracksSection", "#randomTracksList"],
};
const visibleStoreSections = new Set();
const storeRequests = new Map();
const storeCache = new Map();
const renderedStore = new Map();
const pendingStoreRefresh = new Set();
const storeRetryAfter = new Map();
const STORE_CACHE_MS = 4 * 60 * 1000;
const STORE_DISPLAY_MS = 12 * 60 * 1000;
let storeSource = null;
let storeExpiryTimer = null;

function storeUncovered() {
  return screen === "home" && !document.hidden && !confirmDialog.open && !settingsDialog.open
    && document.querySelector("#cloudflare-modal").hidden;
}

function storeVisible(section) {
  return visibleStoreSections.has(section) && storeUncovered();
}

function latestSkeletons(count = 8) {
  return `<div class="store-card latest-skeleton-card" aria-hidden="true">
    <div class="store-card-media shimmer"></div>
    <div class="store-card-body"><span class="shimmer"></span><span class="shimmer"></span></div>
  </div>`.repeat(count);
}

function prepareStoreSkeletons() {
  releaseExit?.finish();
  releaseExit = null;
  document.querySelector("#latestReleasesGrid").inert = false;
  for (const [section, [, target]] of Object.entries(storeSections)) {
    const grid = document.querySelector(target);
    delete grid.dataset.artistKey;
    grid.innerHTML = section === "latest" ? latestSkeletons()
      : section === "recommended" ? '<div class="recommended-page">' + latestSkeletons(6) + "</div>"
      : `<div class="store-skeleton store-skeleton-${section}" aria-hidden="true">${'<span class="shimmer"></span>'.repeat(section === "artists" ? 1 : 3)}</div>`;
    grid.setAttribute("aria-busy", "true");
  }
}

function scheduleStoreExpiry() {
  clearTimeout(storeExpiryTimer);
  const next = Math.min(...Object.keys(storeSections)
    .filter(storeVisible)
    .map((section) => renderedStore.get(section)?.at + STORE_DISPLAY_MS)
    .filter((expiry) => expiry > Date.now()));
  if (Number.isFinite(next)) {
    storeExpiryTimer = setTimeout(syncStoreVisibility, next - Date.now());
  }
}

function syncStoreVisibility() {
  document.body.classList.toggle("ambient-live", storeUncovered() && visibleStoreSections.has("artists"));
  startArtistAutoAdvance();
  document.querySelector("#artistCarousel").classList.toggle("store-offscreen", !storeVisible("carousel"));
  for (const [section, [selector]] of Object.entries(storeSections)) {
    const visible = storeVisible(section);
    document.querySelector(selector).classList.toggle("store-offscreen", !visible);
    if (!visible && !(section === "artists" && pendingStoreRefresh.has(section) && storeUncovered())) cancelStoreRequest(section);
    else loadStoreSection(section);
  }
  scheduleStoreExpiry();
  void refreshVisibleOwnership();
}

function watchStoreVisibility() {
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.intersectionRatio > 0) visibleStoreSections.add(entry.target.dataset.storeSection);
      else visibleStoreSections.delete(entry.target.dataset.storeSection);
    }
    syncStoreVisibility();
  });
  for (const [section, [selector]] of Object.entries(storeSections)) {
    const element = document.querySelector(selector);
    element.dataset.storeSection = section;
    observer.observe(element);
  }
  const carousel = document.querySelector("#artistCarousel");
  carousel.dataset.storeSection = "carousel";
  observer.observe(carousel);
  const panels = new MutationObserver(syncStoreVisibility);
  for (const element of [confirmDialog, settingsDialog, document.querySelector("#cloudflare-modal")]) {
    panels.observe(element, { attributeFilter: ["open", "hidden"] });
  }
  document.addEventListener("visibilitychange", () => {
    syncStoreVisibility();
  });
}

function storeLoading(section, loading, message = "") {
  const grid = document.querySelector(storeSections[section][1]);
  grid.setAttribute("aria-busy", String(loading));
  if (section === "recommended") {
    document.querySelector("#refreshStoreBtn").disabled = loading;
    document.querySelector("#recommendedStatus").textContent = message || (loading ? "Aggiornamento…" : "");
  }
}

function cancelStoreRequest(section) {
  const current = storeRequests.get(section);
  if (!current) return;
  storeRequests.delete(section);
  current.controller.abort();
  storeLoading(section, false);
}

function applyStoreSection(section, key, payload, at) {
  const target = document.querySelector(storeSections[section][1]);
  const finishShimmer = fadeSkeletons(target);
  if (section === "artists") {
    const selected = storeArtists[activeArtistIndex]?.name;
    storeArtists = payload.artists || [];
    activeArtistIndex = Math.max(0, storeArtists.findIndex((artist) => artist.name === selected));
    renderArtistCarousel();
    const stats = payload.library_stats || {};
    document.querySelector("#artistsSubtitle").textContent = stats.files
      ? `${stats.artists} artisti · ${stats.files} file indicizzati in Navidrome`
      : "Artisti suggeriti per iniziare la libreria";
  } else if (section === "latest") {
    applyArtistReleasesPayload(payload.artist, payload);
  } else if (payload.lucida_ready === false) {
    const grid = document.querySelector(storeSections[section][1]);
    if (!renderedStore.has(section)) {
      grid.innerHTML = `<p class="empty-state">${escapeHtml(payload.message || "Sessione lucida.to non pronta.")}</p>`;
    }
    storeLoading(section, false, payload.message || "Sessione lucida.to non pronta.");
  } else if (section === "recommended") {
    renderRecommended(payload.recommended || []);
  } else {
    renderRandomTracks(payload.random_tracks || []);
  }
  finishShimmer();
  if (section !== "artists") {
    revealVisible(target, ".store-card:not(.latest-skeleton-card), .random-track-row");
  }
  renderedStore.set(section, { key, at });
  void refreshVisibleOwnership();
  const ids = new Set(Array.from(document.querySelectorAll(".store-section [data-item-id]"),
    (element) => element.dataset.itemId));
  for (const id of storeItemMap.keys()) {
    if (!ids.has(id)) storeItemMap.delete(id);
  }
  syncPlayButtonsUI();
}

let releaseExit;

function transitionReleases(grid, artist, key) {
  releaseExit?.finish();
  grid.dataset.artistKey = key;
  renderedStore.delete("latest");
  const cards = storeVisible("latest") && !reducedMotion.matches
    ? [...grid.querySelectorAll(".store-card[data-item-id]")].filter(card => {
        const rect = card.getBoundingClientRect();
        return rect.height && rect.bottom > 0 && rect.top < innerHeight;
      }) : [];
  function replace() {
    grid.inert = false;
    document.querySelector("#latestArtistName").textContent = artist;
    grid.innerHTML = latestSkeletons();
    grid.setAttribute("aria-busy", "true");
  }
  if (!cards.length) {
    releaseExit = null;
    return replace();
  }
  grid.inert = true;
  entrances.get(grid)?.disconnect();
  const animations = cards.map((card, index) => {
    card.getAnimations().forEach(animation => animation.cancel());
    return card.animate([
      { opacity: 1, transform: "none", filter: "none" },
      { opacity: 0, transform: "translateY(-9px)", filter: "blur(5.5px)" },
    ], { duration: 270, delay: Math.min(index, 5) * 30, easing: "ease-in", fill: "forwards" });
  });
  const exit = {
    finish() { animations.forEach(animation => animation.finish()); },
    done: Promise.allSettled(animations.map(animation => animation.finished)).then(() => {
      if (releaseExit !== exit) return;
      releaseExit = null;
      if (grid.dataset.artistKey === key) replace();
    }),
  };
  releaseExit = exit;
}

async function loadStoreSection(section) {
  const refreshArtists = section === "artists" && pendingStoreRefresh.has(section);
  if (!storeSource || (section !== "latest" && !storeVisible(section) && !(refreshArtists && storeUncovered()))) return;
  const artist = section === "latest" ? storeArtists[activeArtistIndex]?.name : null;
  if (section === "latest" && !artist) return;
  const mode = section === "recommended" ? storeMode : "random";
  const key = JSON.stringify([storeSource, section, artist || mode]);
  const pending = storeRequests.get(section);
  const refresh = pendingStoreRefresh.has(section);
  if (pending?.key === key) return;
  cancelStoreRequest(section);
  const cached = storeCache.get(key);
  const cacheValid = !refresh && cached && Date.now() - cached.at < STORE_CACHE_MS;
  if (section === "latest") {
    const grid = document.querySelector("#latestReleasesGrid");
    if (grid.dataset.artistKey !== key) {
      storeRetryAfter.delete(section);
      transitionReleases(grid, artist, key);
    }
    if (!storeVisible(section)) return;
  }
  const rendered = renderedStore.get(section);
  if (!refresh && Date.now() < (storeRetryAfter.get(section) || 0)) return;
  if (!refresh && rendered?.key === key && Date.now() - rendered.at < STORE_DISPLAY_MS) return;
  if (cacheValid) {
    if (section === "latest" && releaseExit) {
      await releaseExit.done;
      if (document.querySelector("#latestReleasesGrid").dataset.artistKey !== key ||
          !storeVisible(section) || renderedStore.get(section)?.key === key) return;
    }
    applyStoreSection(section, key, cached.payload, cached.at);
    storeLoading(section, false);
    scheduleStoreExpiry();
    return;
  }

  const controller = new AbortController();
  const operation = { key, controller };
  storeRequests.set(section, operation);
  storeLoading(section, true);
  let message = "";
  try {
    const revision = libraryRevision;
    const path = section === "latest"
      ? `/api/store/artist-releases?artist=${encodeURIComponent(artist)}`
      : `/api/store/discover?${new URLSearchParams({ section, mode, refresh: String(refresh) })}`;
    const payload = await request(path, { signal: controller.signal });
    if (section === "latest" && releaseExit) await releaseExit.done;
    if (storeRequests.get(section) !== operation ||
        (!storeVisible(section) && !(refreshArtists && storeUncovered()))) return;
    if (payload.service && payload.service !== storeSource) return;
    if (section === "latest" && artist !== storeArtists[activeArtistIndex]?.name) return;
    pendingStoreRefresh.delete(section);
    storeRetryAfter.delete(section);
    if (revision) {
      for (const list of [payload.releases, payload.recommended, payload.random_tracks]) {
        list?.filter(isOwned).forEach(item => ownershipRevisions.set(item, revision));
      }
    }
    if (storeCache.size >= 32) storeCache.delete(storeCache.keys().next().value);
    const at = Date.now();
    storeCache.set(key, { payload, at });
    applyStoreSection(section, key, payload, at);
    if (section === "recommended" && payload.lucida_ready === false) message = payload.message || "Sessione non pronta.";
  } catch (error) {
    if (section === "latest" && releaseExit) await releaseExit.done;
    if (controller.signal.aborted || storeRequests.get(section) !== operation) return;
    pendingStoreRefresh.delete(section);
    storeRetryAfter.set(section, Date.now() + 15000);
    message = error.message;
    if (section === "latest" || !renderedStore.has(section)) {
      renderedStore.delete(section);
      const target = document.querySelector(storeSections[section][1]);
      const finishShimmer = fadeSkeletons(target);
      target.innerHTML = `<p class="empty-state">${escapeHtml(message)}</p>`;
      finishShimmer();
    }
  } finally {
    if (storeRequests.get(section) === operation) {
      storeRequests.delete(section);
      storeLoading(section, false, message);
    }
    if (!controller.signal.aborted && section === "artists") {
      startArtistAutoAdvance();
      loadStoreSection("latest");
    }
    if (!controller.signal.aborted) scheduleStoreExpiry();
  }
}

function invalidateStore() {
  for (const section of storeRequests.keys()) cancelStoreRequest(section);
  storeCache.clear();
  storeRetryAfter.clear();
  for (const rendered of renderedStore.values()) rendered.at = 0;
  clearTimeout(storeExpiryTimer);
}

function loadStoreDiscover({ refresh = false } = {}) {
  if (storeSource !== currentSettings.service) {
    invalidateStore();
    pendingStoreRefresh.clear();
    storeSource = currentSettings.service;
    storeArtists = [];
    activeArtistIndex = 0;
    storeItemMap.clear();
    renderedStore.clear();
    prepareStoreSkeletons();
    document.querySelector("#recommendedDots").innerHTML = "";
  } else if (refresh) {
    invalidateStore();
  }
  syncStoreVisibility();
}

/** ---------- Quick Download (+) & Store Album Preview Modal ---------- */
async function quickDownloadItem(item, triggerButton) {
  if (!item) return;
  if (item.kind === "album" || isOwned(item)) {
    await openStoreAlbumModal(item, triggerButton);
    return;
  }

  const originalLabel = triggerButton ? triggerButton.textContent : "+";
  if (triggerButton) {
    triggerButton.disabled = true;
    triggerButton.textContent = "…";
  }

  const originScreen = screen;
  const panelGeneration = confirmPanelGeneration;
  try {
    const preview = await request(`/api/candidates/${item.id}/preview`, { method: "POST" });
    if (screen !== originScreen || confirmPanelGeneration !== panelGeneration || confirmDialog.open
        || (triggerButton && !triggerButton.isConnected)) return;
    if (isOwned(preview) || preview.dolby_atmos || preview.atmos_pending) {
      await openStoreAlbumModal(item, triggerButton, preview);
      return;
    }
    const numbers = (preview.tracks || [])
      .filter((t) => t.available && !isOwned(t))
      .map((t) => t.number);
    if (!numbers.length) {
      throw new Error("Nessuna traccia scaricabile trovata per questo brano.");
    }
    const job = await request(`/api/candidates/${item.id}/download`, {
      method: "POST",
      body: JSON.stringify({ track_numbers: numbers }),
    });
    showToast(`Download avviato: ${item.title}`);
    showNewDownload(job, item.artwork_url);
  } catch (error) {
    showToast(error.message);
    loadAccessStatus();
  } finally {
    if (triggerButton) {
      triggerButton.disabled = false;
      triggerButton.textContent = originalLabel;
    }
  }
}

// Only resize known catalog URL schemes. Preserve provider paths and signatures.
function panelArtwork(url) {
  if (/^https:\/\/[^/]+\.mzstatic\.com\//i.test(url)) {
    return url.replace(/\/(\d+)x\d+bb(?=\.)/, (size, width) =>
      Number(width) < 600 ? "/600x600bb" : size);
  }
  if (/^https:\/\/[^/]+\.dzcdn\.net\/images\/cover\//i.test(url)) {
    return url.replace(/\/(\d+)x\d+(?=-000000-80-0-0\.jpg$)/, (size, width) =>
      Number(width) < 1000 ? "/1000x1000" : size);
  }
  if (url.startsWith("https://resources.tidal.com/images/")) {
    return url.replace(/\/(80|160|320|640)x\1\.jpg$/, "/1280x1280.jpg");
  }
  return url;
}

async function upgradeCover(hero, url) {
  if (!url) return;
  const target = panelArtwork(url);
  if (hero.dataset.request === target) return;
  hero.dataset.request = target;
  const current = hero.querySelector("img:last-child");
  const source = "/api/artwork?url=" + encodeURIComponent(target);
  if (current?.getAttribute("src") === source) return;
  const image = new Image();
  image.src = source;
  try {
    await image.decode();
    if (!hero.isConnected || hero.dataset.request !== target || !confirmDialog.open ||
        (current && current.naturalWidth >= image.naturalWidth)) return;
    image.alt = confirmDialog.querySelector("#confirmTitle").textContent;
    image.className = "sheet-cover";
    hero.append(image);
    lightAlbum(image);
    if (!reducedMotion.matches) await image.animate([{ opacity: 0 }, { opacity: 1 }], 300).finished;
    [...hero.children].forEach(child => {
      if (child !== image && hero.lastElementChild === image) child.remove();
    });
  } catch {
    // The provider may only have a thumbnail for this release.
  }
}

function lightAlbum(image, fade = false) {
  whenLoaded(image, () => {
    if (!image.isConnected || image.nextElementSibling || !image.naturalWidth) return;
    image.parentElement.style.setProperty("--sheet-artwork", `url(${JSON.stringify(image.src)})`);
    if (image.parentElement.classList.contains("shimmer")) {
      image.parentElement.classList.remove("shimmer");
      if (fade && !reducedMotion.matches) image.animate([{ opacity: 0 }, { opacity: 1 }], 180);
    }
    const palette = sampleArtwork(image);
    if (!palette) return;
    confirmDialog.style.setProperty("--album-base", palette.base);
    confirmDialog.style.setProperty("--album-shade", palette.shade);
  });
}

// Observe only pending entrances. Replacing a section releases its old observer.
const entrances = new WeakMap();
function revealVisible(container, selector, tracks = false) {
  entrances.get(container)?.disconnect();
  if (reducedMotion.matches) return;
  const observer = new IntersectionObserver(entries => {
    if (entrances.get(container) !== observer) return;
    let order = 0;
    for (const { target, isIntersecting } of entries) {
      if (!isIntersecting || !target.isConnected) continue;
      observer.unobserve(target);
      if (reducedMotion.matches || (!tracks && container !== resultList && !storeUncovered())) continue;
      const opening = tracks && albumMotion?.playState === "running";
      const start = opening ? Math.max(0, 115 - albumMotion.currentTime) : 0;
      const delay = start + Math.min(order++, tracks ? 7 : 5) * (tracks ? 30 : 40);
      const blur = order <= 8;
      target.animate([
        { opacity: 0, transform: "translateY(10px)", filter: !blur ? "none" : tracks ? "blur(3.5px)" : "blur(5.5px)" },
        { opacity: 1, transform: "none" },
      ], { duration: tracks ? 350 : 370, delay, fill: "backwards", easing: "cubic-bezier(.2,.8,.2,1)" });
    }
  });
  entrances.set(container, observer);
  const observe = () => container.querySelectorAll(selector).forEach(node => observer.observe(node));
  if (!tracks && document.body.classList.contains("splash-active") &&
      !document.body.classList.contains("cards-reveal-ready")) {
    const ready = new MutationObserver(() => {
      if (!document.body.classList.contains("cards-reveal-ready")) return;
      ready.disconnect();
      if (entrances.get(container) === observer) observe();
    });
    ready.observe(document.body, { attributes: true, attributeFilter: ["class"] });
  } else observe();
}

function renderConfirmSheet({
  title,
  artist,
  meta,
  artworkUrl,
  ownership,
  navigation = null,
  forceNew = false,
  searchFallback = "",
  tracks = null,
  selectedNumbers = null,
  allAlreadyOwned = false,
  atmosStatus = "unknown",
  errorMessage = "",
}) {
  confirmPendingFormat = null;
  confirmDialog.dataset.allOwned = allAlreadyOwned ? "true" : "false";
  confirmSheetTracks = tracks;
  const mornye = currentSettings.service === "proxi-mornye";
  const dual = mornye;
  const heroArt = artworkUrl
    ? `<img class="sheet-cover" src="/api/artwork?url=${encodeURIComponent(artworkUrl)}" alt="${escapeHtml(title)}">`
    : '<div class="sheet-cover sheet-cover-fallback" aria-hidden="true">♫</div>';

  let tracksBody = "";
  if (errorMessage) {
    tracksBody = `<p class="empty-state">${escapeHtml(errorMessage)}${searchFallback
      ? ` <button class="text-button" type="button" data-music-search="${escapeHtml(searchFallback)}">Cerca nel catalogo</button>` : ""}</p>`;
  } else if (!tracks) {
    tracksBody = `<div class="sheet-select-bar sheet-select-placeholder shimmer" role="status">Caricamento tracce…</div>
      <ol class="track-list sheet-track-skeletons" aria-hidden="true">${'<li><span class="shimmer"></span><span class="shimmer"></span><span class="shimmer"></span></li>'.repeat(5)}</ol>`;
  } else {
    tracksBody = `
      <div class="sheet-select-bar">
        <button id="sheetToggleSelectAll" type="button">Seleziona tutte</button>
        <button id="sheetClearSelection" type="button">Deseleziona tutte</button>
        <span class="selection-count modal-selection-count" aria-live="polite"></span>
      </div>
      ${trackListMarkup(tracks, true)}`;
  }

  // Keep the hero, scroll position and transition alive while the preview resolves.
  const updating = !forceNew && confirmDialog.open && confirmDialog.querySelector(".sheet-scroll");
  if (!updating) {
    confirmDialog.style.removeProperty("--album-base");
    confirmDialog.style.removeProperty("--album-shade");
    confirmDialog.innerHTML = `
      <div class="sheet-toolbar">
        <button id="rejectDownload" class="sheet-close-btn" type="button" aria-label="Chiudi"><svg viewBox="0 0 24 24"><path d="m15 4-8 8 8 8"/></svg></button>
        <strong aria-hidden="true"></strong>
      </div>
      <div class="sheet-scroll">
        <div class="sheet-hero"><div class="hero-image"></div><div class="sheet-hero-fade"></div></div>
        <div class="sheet-header">
          <h2 id="confirmTitle"></h2>
          <p class="sheet-artist"></p>
          <div id="confirmAlbumLink" class="sheet-album-link" hidden></div>
          <div class="album-formats">
            <span id="confirmSubtitle" class="sheet-meta"></span><span id="confirmOwnership" class="inline-ownership"></span><span id="confirmAtmosBadge" class="sheet-meta" hidden>Dolby Atmos</span>
          </div>
          <div class="sheet-cta-row">
            <button type="button" id="acceptDownload" data-choose-format="flac" disabled>
              <svg viewBox="0 0 24 24"><path d="M12 2v14m-5-5 5 5 5-5M4 21h16"/></svg>Scarica FLAC
            </button>
            <button type="button" data-choose-format="atmos" disabled aria-label="Scarica Dolby Atmos">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2v14m-5-5 5 5 5-5M4 21h16"/></svg>
              <img src="/static/dolby_logo.png?v=2" alt="" class="sheet-dolby-logo">
            </button>
          </div>
          <p id="downloadPauseNotice" class="job-warning" hidden></p>
        </div>
        <div class="sheet-tracks-wrap"><div id="confirmTracks" class="sheet-tracks"></div></div>
      </div>
      <div class="format-sheet-backdrop" id="formatSheetOverlay" hidden>
        <div class="format-sheet-card" role="dialog" aria-modal="true" aria-labelledby="formatConfirmText">
        <p id="formatPauseNotice" class="job-warning" hidden></p>
        <div id="formatConfirmStep">
          <p class="format-sheet-eyebrow">CONFERMA DOWNLOAD</p>
          <h3 id="formatConfirmText" class="format-sheet-title"></h3>
          <div class="format-confirm-actions">
            <button type="button" class="format-confirm-no" id="formatConfirmNo">No</button>
            <button type="button" class="format-confirm-yes" id="formatConfirmYes">Sì</button>
          </div>
        </div>
      </div>
    </div>`;

    bindAlbumScroll();
  }
  const hero = confirmDialog.querySelector(".hero-image");
  if (!updating || !hero.querySelector("img")) {
    hero.style.removeProperty("--sheet-artwork");
    hero.dataset.art = artworkUrl;
    hero.classList.toggle("shimmer", Boolean(artworkUrl));
    hero.innerHTML = heroArt;
    const image = hero.querySelector("img");
    image?.addEventListener("error", () => {
      image.hidden = true;
      hero.classList.remove("shimmer");
    }, { once: true });
    lightAlbum(image, true);
  }
  upgradeCover(hero, artworkUrl);
  confirmDialog.querySelector("#confirmTitle").textContent = title;
  confirmDialog.querySelector(".sheet-toolbar strong").textContent = title;
  confirmDialog.querySelector(".sheet-artist").innerHTML = musicArtistsMarkup({ artist, navigation });
  const subtitle = [meta, tracks && "Lossless"].filter(Boolean).map(escapeHtml);
  const albumLink = navigation?.album;
  const albumLine = confirmDialog.querySelector("#confirmAlbumLink");
  albumLine.replaceChildren();
  albumLine.hidden = !albumLink?.title;
  if (albumLink?.title) {
    const album = { ...albumLink, artist: albumLink.artist || artist, artwork_url: artworkUrl };
    albumLine.innerHTML = album.navigation?.ref?.id ? musicPanelLink(album, album.title) :
      `<button class="music-link" type="button" data-music-search="${escapeHtml(album.title + " " + album.artist)}">${escapeHtml(album.title)}</button>`;
  }
  confirmDialog.querySelector("#confirmSubtitle").innerHTML = subtitle.join("  ·  ");
  confirmDialog.querySelector("#confirmOwnership").innerHTML = ownershipMark({ ownership });
  confirmDialog.dataset.dolbyAtmos = String(dual);
  const badge = confirmDialog.querySelector("#confirmAtmosBadge");
  badge.hidden = !dual;
  badge.textContent = atmosProbeLabel(atmosStatus);
  const atmosButton = confirmDialog.querySelector('[data-choose-format="atmos"]');
  atmosButton.setAttribute("aria-hidden", String(!dual));
  const list = confirmDialog.querySelector("#confirmTracks");
  const finishShimmer = fadeSkeletons(list);
  list.innerHTML = tracksBody;
  finishShimmer();
  if (tracks) revealVisible(list, ".sheet-track", true);
  if (tracks && selectedNumbers) {
    const selectedSet = new Set(selectedNumbers);
    confirmDialog.querySelectorAll(".track-choice:not(:disabled)").forEach((choice) => {
      choice.checked = selectedSet.has(Number(choice.value));
    });
  }
  if (tracks) {
    syncModalTrackSelection(allAlreadyOwned);
    if (updating && mornye) refreshMenuSuspension("atmos");
  }
}

async function openStoreAlbumModal(item, origin, loadedPreview = null, snapshot = null) {
  if (!item) return;
  const leaving = confirmDialog.classList.contains("is-leaving");
  if (!restoringMusicRoute) {
    if (panelBackPending) return;
    if (leaving && (origin || item.id === confirmCandidate ||
        (confirmSheetItem && musicPanelKey(confirmSheetItem) === musicPanelKey(item)))) return;
  }
  const sourceItem = item;
  if (!restoringMusicRoute && confirmDialog.open && !leaving &&
      activeMusicRoute?.panel && musicPanelKey(activeMusicRoute.panel) === musicPanelKey(item)) return;
  recordMusicPanel(item);
  confirmPanelGeneration++;
  albumPreviewRequest?.abort();
  const controller = new AbortController();
  albumPreviewRequest = controller;
  const isCurrent = () => !controller.signal.aborted && albumPreviewRequest === controller && confirmDialog.open
    && !confirmDialog.classList.contains("is-leaving") && confirmCandidate === item.id;
  confirmIsInteractiveAlbum = true;
  confirmCandidate = item.id;
  confirmSheetItem = null;
  confirmTrackNumbers = [];

  renderConfirmSheet({
    title: item.title,
    artist: item.artist,
    meta:
      currentSettings.service === "proxi-mornye"
        ? "Caricamento tracce da Proxi-Mornye..."
        : "Caricamento tracce da lucida.to...",
    artworkUrl: item.artwork_url || "",
    navigation: item.navigation,
    forceNew: true,
  });
  openConfirmModal();

  try {
    const fromHistory = origin?.hasAttribute("data-open");
    const reuse = loadedPreview && (!snapshot || Date.now() - loadedPreview.panelLoadedAt < 60000);
    const preview = reuse ? loadedPreview : await loadPanelPreview(item, controller.signal);
    if (!isCurrent()) return;
    item = { ...item, id: preview.id || item.id, identity: preview.identity || item.identity,
      navigation: preview.navigation || item.navigation };
    confirmCandidate = item.id;
    confirmSheetItem = { ...item, ...preview, panelLoadedAt: reuse ? (loadedPreview.panelLoadedAt || Date.now()) : Date.now() };
    syncMusicPanelReference(confirmSheetItem);
    if (!snapshot && (fromHistory || origin?.matches(".result-row"))) rememberSearch(confirmSheetItem);
    if (libraryRevision && !snapshot) {
      ownershipRevisions.set(confirmSheetItem, libraryRevision);
      preview.tracks.forEach(track => ownershipRevisions.set(track, libraryRevision));
    }
    applyCandidateOwnership(sourceItem.id, preview.ownership);
    for (const target of artistOwnershipVisible) {
      if (preview.ownership && musicPanelKey(target.item) === musicPanelKey(sourceItem)) {
        target.item.ownership = preview.ownership;
        target.apply(target.item);
      }
    }
    applyCandidateOwnership(item.id, preview.ownership);
    if (preview.ownership) sourceItem.ownership = preview.ownership;
    const availableCount = preview.available_count || 0;
    const label = preview.tracks.length === 1 ? "traccia" : "tracce";
    const artUrl = preview.artwork_url || item.artwork_url || "";
    renderConfirmSheet({
      title: preview.title,
      artist: preview.artist,
      meta: `${preview.tracks.length} ${label} · ${availableCount} disponibili`,
      ownership: preview.ownership,
      artworkUrl: artUrl,
      tracks: preview.tracks,
      navigation: confirmSheetItem.navigation,
      selectedNumbers: snapshot?.selected || null,
      allAlreadyOwned: Boolean(preview.already_downloaded),
      atmosStatus: preview.atmos_status || (preview.dolby_atmos ? "available" : "unknown"),
    });
    const markAtmosTracks = numbers => {
      confirmDialog.querySelector("[data-atmos-coverage]")?.remove();
      if (preview.tracks.length < 2 || !numbers.length) return;
      const subtitle = confirmDialog.querySelector("#confirmSubtitle");
      const coverage = document.createElement("span");
      coverage.dataset.atmosCoverage = "";
      coverage.textContent = ` · Atmos segnalato per ${numbers.length} di ${preview.tracks.length}`;
      subtitle.append(coverage);
      for (const number of numbers) {
        const row = confirmDialog.querySelector(`[data-track-number="${number}"] .track-artist`);
        if (row && !row.hasAttribute("data-atmos-marked")) {
          row.dataset.atmosMarked = "";
          row.append(" · Atmos");
        }
      }
    };
    markAtmosTracks(preview.tracks.filter(track => track.atmos_hint).map(track => track.number));
    if (preview.atmos_pending) {
      const status = document.createElement("span");
      status.textContent = " · Verifica Atmos…";
      confirmDialog.querySelector("#confirmSubtitle").append(status);
      request(`/api/candidates/${encodeURIComponent(item.id)}/atmos`, {
        method: "POST", signal: controller.signal,
      }).then(result => {
        if (!isCurrent() || result.id !== item.id) return;
        status.remove();
        const hinted = result.hinted_tracks || [];
        for (const track of confirmSheetItem.tracks) {
          if (hinted.includes(track.number)) track.atmos_hint = true;
        }
        markAtmosTracks(confirmSheetItem.tracks.filter(track => track.atmos_hint).map(track => track.number));
        confirmSheetItem.atmos_status = result.atmos_status;
        confirmSheetItem.atmos_pending = !["available", "unavailable"].includes(result.atmos_status);
        confirmSheetItem.dolby_atmos = Boolean(result.dolby_atmos);
        confirmDialog.querySelector("#confirmAtmosBadge").textContent = atmosProbeLabel(result.atmos_status);
      }).catch(() => {
        if (isCurrent()) status.remove();
      });
    }
    if (snapshot?.panelScroll) confirmDialog.querySelector(".sheet-scroll").scrollTop = snapshot.panelScroll;
    syncPlayButtonsUI();
    void refreshVisibleOwnership();
  } catch (error) {
    if (controller.signal.aborted || !isCurrent()) return;
    renderConfirmSheet({
      title: item.title,
      artist: item.artist,
      meta: "Errore caricamento",
      artworkUrl: item.artwork_url || "",
      errorMessage: error.message,
      searchFallback: [404, 409].includes(error.status) ? `${item.title} ${item.artist || ""}` : "",
      navigation: item.navigation,
    });
    showToast(error.message);
    loadAccessStatus();
  }
}

function paintSheetTrackOwnership(item) {
  const row = confirmDialog.querySelector(`[data-track-number="${item.number}"]`);
  if (!row) return;
  const choice = row.querySelector(".track-choice");
  const disabled = !item.available || isOwned(item);
  if (choice.disabled !== disabled) choice.checked = !disabled;
  choice.disabled = disabled;
  row.querySelector("[data-ownership]").innerHTML = ownershipMark(item);
}

function syncModalTrackSelection(allAlreadyOwned = false) {
  const container = document.querySelector("#confirmTracks");
  if (!container) return;
  const choices = [...container.querySelectorAll(".track-choice:not(:disabled)")];
  const selected = choices.filter((c) => c.checked);
  confirmTrackNumbers = selected.map((c) => Number(c.value));
  const count = container.querySelector(".modal-selection-count");
  container.querySelector("#sheetToggleSelectAll").disabled = selected.length === choices.length;
  container.querySelector("#sheetClearSelection").disabled = !selected.length;
  count.textContent = !choices.length && allAlreadyOwned ? "Già in libreria"
    : selected.length === 1 ? "1 selezionata" : `${selected.length} selezionate`;
  renderMenuSuspensions();
}

/** ---------- Search Results & Tracklist Preview ---------- */
function resultMarkup(result, index) {
  const album = result.kind === "album";
  const previewKey = `search:${result.id}`;
  const isDownloaded = isOwned(result);
  const playBtn = !album
    ? `<button class="row-play-btn" type="button" data-preview-key="${escapeHtml(previewKey)}" data-title="${escapeHtml(result.title)}" data-artist="${escapeHtml(result.artist)}" data-artwork="${escapeHtml(result.artwork_url || "")}" data-preview-url="${escapeHtml(result.preview_url || "")}" aria-label="Anteprima ${escapeHtml(result.title)}">${PLAY_ICON_SVG}</button>`
    : "";
  return `<article class="result-row" data-candidate="${escapeHtml(result.id)}" style="animation-delay:${Math.min(index * 30, 240)}ms">
    ${artworkMarkup(result.artwork_url, result.title)}
    <div>
      <p class="result-title"><span class="result-kind">${album ? "Album" : "Brano"}</span>${escapeHtml(result.title)}</p>
      <p class="result-meta">${musicArtistsMarkup(result)}${result.album && !album ? ` · ${escapeHtml(result.album)}` : ""}</p>
    </div>
    <div class="result-actions">
      <span class="inline-ownership" data-ownership>${ownershipMark(result)}</span>
      ${playBtn}
      <button class="text-button preview-button" type="button">${isDownloaded ? "Dettagli" : "Apri"}</button>
    </div>
  </article>`;
}

/** Search the selected provider and render its track and album candidates. */
async function searchMusic(query, { restoreScroll } = {}) {
  if (!query) return;
  pendingSearch?.abort();
  const controller = new AbortController();
  pendingSearch = controller;
  document.activeElement?.blur();
  navigate("search", true);
  catalogInput.value = query;
  void searchArtists(query);
  searchResultMap.clear();
  document.querySelector("#resultsTitle").textContent = query;
  document.querySelector("#resultCount").textContent = "";

  searchButton.disabled = true;
  searchButton.querySelector("span").textContent = "Cerco...";
  resultsSection.hidden = false;
  resultList.innerHTML = '<div class="query-skeleton" aria-hidden="true"><i class="shimmer"></i><div><i class="shimmer"></i><i class="shimmer"></i></div></div>'.repeat(6);
  try {
    const revision = libraryRevision;
    const payload = await request("/api/search", {
      method: "POST",
      body: JSON.stringify({ query }),
      signal: controller.signal,
    });
    if (controller.signal.aborted) return;
    document.querySelector("#resultsTitle").textContent = query;
    document.querySelector("#resultCount").textContent = `${payload.results.length} TROVATI`;
    searchResultMap.clear();
    payload.results.forEach(item => {
      searchResultMap.set(item.id, item);
      if (revision && isOwned(item)) ownershipRevisions.set(item, revision);
    });
    const finishShimmer = fadeSkeletons(resultList);
    resultList.innerHTML = payload.results.length
      ? payload.results.map(resultMarkup).join("")
      : '<p class="empty-state">Nessun risultato. Prova con un’altra ricerca.</p>';
    syncPlayButtonsUI();
    finishShimmer();
    revealVisible(resultList, ".result-row");
    if (screen === "search" && restoreScroll) window.scrollTo(0, restoreScroll);
    void refreshVisibleOwnership();
  } catch (error) {
    if (controller.signal.aborted) return;
    const needsSession = error.message.toLocaleLowerCase().includes("sessione");
    const message = needsSession
      ? "Prepara la sessione lucida.to prima di cercare."
      : error.message;
    resultList.innerHTML = `<div class="empty-state">${escapeHtml(message)}${needsSession ? ' <button class="text-button" id="openSearchSettings" type="button">Apri impostazioni</button>' : ""}</div>`;
    resultList.querySelector("#openSearchSettings")?.addEventListener("click", openSettings);
    showToast(message);
    loadAccessStatus();
  } finally {
    if (controller !== pendingSearch) return;
    pendingSearch = null;
    searchButton.disabled = false;
    searchButton.querySelector("span").textContent = "Cerca";
  }
}

/** Render the track list returned by the selected result's preview (with 30s audio play button). */
function trackMarkup(track, selectable) {
  const number = String(track.number).padStart(2, "0");
  const link = confirmSheetItem?.kind === "album" && track.navigation?.ref?.id
    ? musicPanelLink({ ...track, kind: "track" }, track.title) : escapeHtml(track.title);
  const title = `${link} <span class="inline-ownership" data-ownership>${ownershipMark(track)}</span>${!track.available ? ' <span class="track-unavailable">non disponibile</span>' : ""}`;
  const previewKey = `track:${selectable ? confirmCandidate : ""}:${track.number}:${track.artist}:${track.title}`;
  const playBtn = `<button class="track-mini-play" type="button" data-preview-key="${escapeHtml(previewKey)}" data-title="${escapeHtml(track.title)}" data-artist="${escapeHtml(track.artist)}" data-artwork="${escapeHtml(track.artwork_url || "")}" data-preview-url="${escapeHtml(track.preview_url || "")}" data-music-context="${musicData(musicDescriptor(track))}" aria-label="Anteprima ${escapeHtml(track.title)}">${PLAY_ICON_SVG}</button>`;

  if (selectable) {
    return `<li class="sheet-track" data-track-number="${track.number}">
      <div class="track-pick">
        <input class="track-choice" aria-label="Seleziona ${escapeHtml(track.title)}" type="checkbox" value="${track.number}" ${!track.available || isOwned(track) ? "disabled" : "checked"}>
        <span class="track-number">${number}</span>
        <span class="track-copy"><span class="track-title">${title}</span><span class="track-artist">${musicArtistsMarkup(track)}</span></span>
        ${playBtn}
      </div>
    </li>`;
  }
  return `<li class="track-static">
    <span class="track-number">${number}</span>
    <span class="track-copy"><span class="track-title">${title}</span><span class="track-artist">${musicArtistsMarkup(track)}</span></span>
    ${playBtn}
  </li>`;
}

/** Render a numbered track list, optionally making each title selectable. */
function trackListMarkup(tracks, selectable = false) {
  const discs = tracks.map(track => track.disc_number ?? track.disc);
  const multi = new Set(discs.filter(Boolean)).size > 1;
  return `<ol class="track-list">${tracks.map((track, index) => {
    const heading = multi && discs[index] && discs[index] !== discs[index - 1]
      ? `<li class="disc-title">Disco ${escapeHtml(String(discs[index]))}</li>` : "";
    return heading + trackMarkup(track, selectable);
  }).join("")}</ol>`;
}

/** Keep the bulk selector, selected count, and download button in sync. */
function updateTrackSelection(row) {
  const choices = [...row.querySelectorAll(".track-choice:not(:disabled)")];
  const selected = choices.filter((choice) => choice.checked);
  const selectAll = row.querySelector(".select-all");
  const confirmButton = row.querySelector(".confirm-start");
  const count = row.querySelector(".selection-count");
  if (selectAll) selectAll.checked = choices.length > 0 && selected.length === choices.length;
  if (count) count.textContent = `${selected.length} selezionate`;
  if (confirmButton) {
    confirmButton.disabled = selected.length === 0;
    confirmButton.textContent = selected.length === choices.length
      ? "Scarica tutte"
      : `Scarica selezionate (${selected.length})`;
  }
}

/** Display one enlarged cover with album details above a track list. */
function collectionArtworkMarkup(preview, compact = false) {
  const sizeClass = compact ? "confirm-artwork" : "preview-artwork";
  return `<div class="collection-artwork ${sizeClass}">${artworkMarkup(preview.artwork_url, preview.title)}<div><p class="collection-title">${escapeHtml(preview.title)}</p><p class="collection-artist">${escapeHtml(preview.artist)}</p></div></div>`;
}

/** Resolve a search candidate and open it in the Apple Music full-screen sheet. */
const historyKey = "proxi.recentSearches.v1";
let recentSearches = [];
const historyList = document.querySelector("#historyList");

function sameRecording(a, b) {
  if (a.kind !== b.kind) return false;
  for (const key of ["isrc", "musicbrainz_recording_id", "catalog"]) {
    if (a.identity?.[key] && b.identity?.[key]) {
      if (key !== "catalog" || a.identity.catalog.split(":")[0] === b.identity.catalog.split(":")[0]) {
        return a.identity[key] === b.identity[key];
      }
    }
  }
  return ["kind", "artist", "title", "album"].every(field =>
    (a[field] || "").trim().toLowerCase() === (b[field] || "").trim().toLowerCase());
}

function renderHistory() {
  document.querySelector("#eraseHistory").hidden = !recentSearches.length;
  historyList.innerHTML = recentSearches.map((item, index) => `
    <div class="history-row">
      <div class="history-open history-music-entry">
        ${artworkMarkup(item.artwork_url)}
        <span><button type="button" class="music-link history-title" data-open="${index}">${escapeHtml(item.title)}</button> <span class="inline-ownership" data-ownership>${ownershipMark(item)}</span>
          <small>${item.kind === "album" ? "Album" : "Brano"} · ${musicArtistsMarkup(item)}</small>
          <small>${escapeHtml(serviceName(item.service))}</small></span>
      </div>
      <button class="history-remove" data-remove="${index}" aria-label="Rimuovi ${escapeHtml(item.title)}">×</button>
    </div>`).join("") || '<p class="empty-state">Qui troverai gli album e i brani aperti da Cerca.</p>';
}

function saveHistory(items) {
  recentSearches = items.slice(0, 30);
  try {
    localStorage.setItem(historyKey, JSON.stringify(recentSearches.map(({ ownership, ...item }) => item)));
  } catch {
    // Keep this session usable in restricted browsing modes.
  }
  renderHistory();
}

function rememberSearch({ id, title, artist, kind, album, artwork_url, identity, navigation }) {
  const item = { id, title, artist, kind, album, artwork_url, identity, navigation, service: currentSettings.service };
  saveHistory([item, ...recentSearches.filter(old => !sameRecording(old, item))]);
}

function bindHistory() {
  try {
    const saved = JSON.parse(localStorage.getItem(historyKey));
    if (Array.isArray(saved)) recentSearches = saved.filter(item =>
      item && ["id","title","artist","kind","service"].every(field => typeof item[field] === "string")
      && ["amazon","proxi-mornye"].includes(item.service) && typeof (item.album || "") === "string"
    ).slice(0, 30);
  } catch {
    recentSearches = [];
  }
  renderHistory();
  document.querySelector("#eraseHistory").addEventListener("click", () => saveHistory([]));
  historyList.addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (!button || button.hasAttribute("data-music-artist")) return;
    if (button.hasAttribute("data-remove")) {
      saveHistory(recentSearches.filter((_, i) => i !== Number(button.dataset.remove)));
      return;
    }
    const item = recentSearches[button.dataset.open];
    if (!item) return;
    if (item.service !== currentSettings.service) {
      if (!confirm(`Passare a ${serviceName(item.service)} per aprire ${item.title}?`)) return;
      await switchSource(item.service);
      if (currentSettings.service !== item.service || screen !== "history") return;
    }
    openStoreAlbumModal(item, button);
  });
}

// Candidate IDs expire on the server. Resolve only an unambiguous match.
async function loadPanelPreview(item, signal) {
  const preview = id => request(`/api/candidates/${encodeURIComponent(id)}/preview`, { method: "POST", signal });
  if (item.id) {
    try {
      return await preview(item.id);
    } catch (error) {
      if (error.status !== 404 || signal.aborted) throw error;
    }
  }
  const identity = item.identity || {};
  const [catalog, entity, native] = (identity.catalog || "").split(":");
  const ref = item.navigation?.ref?.id ? item.navigation.ref :
    entity === item.kind ? { catalog, id: native } : {};
  const resolved = await request("/api/catalog/resolve", { method: "POST", signal, body: JSON.stringify({
    kind: item.kind || "track", title: item.title, artist: item.artist || "",
    album: item.album || "", catalog: ref.catalog || "", native: ref.id || "",
    isrc: identity.isrc || "", barcode: identity.barcode || "", duration_ms: identity.duration_ms || 0,
  }) });
  return preview(resolved.id);
}

async function previewCandidate(row) {
  const candidateId = row?.dataset?.candidate;
  if (!candidateId) return;
  const stored = searchResultMap.get(candidateId);
  const titleEl = row.querySelector(".result-title");
  const metaEl = row.querySelector(".result-meta");
  const fallbackTitle = titleEl
    ? [...titleEl.childNodes].filter((n) => n.nodeType === Node.TEXT_NODE).map((n) => n.textContent).join("").trim()
    : "Caricamento...";
  const item = stored || {
    id: candidateId,
    title: fallbackTitle || "Caricamento...",
    artist: metaEl ? metaEl.textContent.split(" · ")[0].trim() : "",
    artwork_url: "",
  };
  await openStoreAlbumModal(item, row);
}

let sheetScrollSaved = false;
function lockBodyScroll() {
  if (sheetScrollSaved) return;
  // A modal makes the document inert. Keep the document box in normal flow.
  lockedScrollY = window.scrollY || window.pageYOffset || 0;
  sheetScrollSaved = true;
}

function unlockBodyScroll() {
  if (!sheetScrollSaved) return;
  sheetScrollSaved = false;
  if (window.scrollY !== lockedScrollY) window.scrollTo(0, lockedScrollY);
}

let albumMotion;
let albumExit;

function animateSurfaceExit(surface) {
  if (reducedMotion.matches || typeof surface.animate !== "function") return null;
  return surface.animate([
    { opacity: 1, transform: "none", filter: "none" },
    { opacity: 0, transform: "translateY(12px)", filter: "blur(8px)" },
  ], { duration: 420, easing: "cubic-bezier(.22,.74,.24,1)", fill: "forwards" });
}
function bindAlbumScroll() {
  const scroller = confirmDialog.querySelector(".sheet-scroll");
  const art = scroller.querySelector(".hero-image");
  const heading = scroller.querySelector("#confirmTitle");
  const header = heading.parentElement;
  let frame = 0;
  let previous = -1;
  scroller.addEventListener("scroll", () => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (!confirmDialog.open || !scroller.isConnected) return;
      const distance = Math.max(100, heading.offsetTop + header.offsetTop - 48);
      const t = Math.min(1, Math.max(0, scroller.scrollTop / distance));
      if (previous === t) return;
      previous = t;
      art.style.transform = reducedMotion.matches ? "none" : `translateY(${42*t}px)`;
      heading.style.opacity = String(Math.min(1, (1-t)*4));
      confirmDialog.classList.toggle("compact", t > .82);
    });
  }, { passive: true });
}

function openConfirmModal() {
  albumExit?.cancel();
  albumExit = null;
  confirmDialog.classList.remove("compact");
  confirmDialog.append(miniPlayer, toast);
  confirmDialog.classList.remove("is-leaving");
  lockBodyScroll();
  if (!confirmDialog.open) {
    document.activeElement?.blur?.();
    const atmosphereAvailable = confirmDialog.dataset.dolbyAtmos === "true";
    confirmDialog.showModal();
    menuSuspensions.clear();
    renderMenuSuspensions();
    refreshMenuSuspension("flac");
    if (atmosphereAvailable) refreshMenuSuspension("atmos");
  }
  albumMotion?.cancel();
  const surface = confirmDialog.querySelector(".sheet-header");
  albumMotion = reducedMotion.matches || typeof surface?.animate !== "function" ? null : surface.animate([
    { opacity: 0, transform: "translateY(12px)" },
    { opacity: 1, transform: "none" },
  ], { duration: 390, easing: "cubic-bezier(.22,.74,.24,1)", fill: "both" });
}

function closeConfirmModal({ fromHistory = false } = {}) {
  if (!confirmDialog.open || confirmDialog.classList.contains("is-leaving")) return;
  if (!fromHistory && goBackMusicPanel()) return;
  albumPreviewRequest?.abort();
  confirmDialog.classList.add("is-leaving");
  const finish = () => {
    if (!confirmDialog.open) return;
    confirmDialog.close();
    confirmDialog.classList.remove("is-leaving");
    unlockBodyScroll();
  };
  // Let any in-flight header entrance finish beneath the whole-sheet exit.
  const exit = albumExit = animateSurfaceExit(confirmDialog);
  if (!exit) return finish();
  exit.finished.then(() => {
    if (albumExit === exit) finish();
  }).catch(() => {});
}

/** Prepare the confirmation dialog using the exact candidate and track list. */
function openConfirmation(row) {
  const panel = row.querySelector(".preview-panel");
  if (!panel) {
    previewCandidate(row);
    return;
  }
  confirmPanelGeneration++;
  confirmIsInteractiveAlbum = true;
  confirmCandidate = row.dataset.candidate;
  const preview = JSON.parse(panel.dataset.preview);
  recordMusicPanel({ ...searchResultMap.get(confirmCandidate), ...preview });
  confirmSheetItem = { ...searchResultMap.get(confirmCandidate), ...preview };
  confirmTrackNumbers = [...panel.querySelectorAll(".track-choice:checked")].map((choice) => Number(choice.value));
  if (!confirmTrackNumbers.length) {
    showToast("Seleziona almeno una traccia.");
    return;
  }
  const countLabel = confirmTrackNumbers.length === 1 ? "traccia" : "tracce";
  const artUrl = preview.artwork_url || "";
  renderConfirmSheet({
    title: preview.title,
    artist: preview.artist,
    meta: `${preview.album ? `${preview.album} · ` : ""}${confirmTrackNumbers.length} ${countLabel} selezionate`,
    artworkUrl: artUrl,
    tracks: preview.tracks,
    ownership: preview.ownership,
    selectedNumbers: confirmTrackNumbers,
    navigation: preview.navigation,
    allAlreadyOwned: Boolean(preview.already_downloaded),
    atmosStatus: preview.atmos_status || (preview.dolby_atmos ? "available" : "unknown"),
  });
  openConfirmModal();
  syncPlayButtonsUI();
}

function withLocalDeadlines(state) {
  return {
    ...state,
    checked: performance.now(),
    wallChecked: Date.now(),
  };
}

function suspensionRemaining(state, until) {
  return Math.max(0, (until - state.server_time) * 1000 - (performance.now() - state.checked));
}

function currentSuspensions(state) {
  const active = state?.sources?.filter(({ until }) => !until || suspensionRemaining(state, until)) || [];
  let global = false;
  return active.filter(({ scope }) => {
    if (scope !== "global") return true;
    if (global) return false;
    global = true;
    return true;
  });
}

function pauseCountdown(state) {
  const deadlines = currentSuspensions(state).filter(row => row.until)
    .map(row => suspensionRemaining(state, row.until));
  return deadlines.length ? Math.ceil(Math.min(...deadlines) / 1000) : 0;
}

function downloadPausedText(state) {
  if (state.reason === "publication") return "Riprova la pubblicazione locale.";
  if (state.reason === "storage") return "In attesa del volume o di spazio disponibile.";
  if (state.reason === "shared_verification" || state.mornye_validation_required) {
    if (state.can_retry) return "Pausa della sessione Mornye terminata. Puoi riprovare il download.";
    const backoff = state.mornye_backoff_until ? suspensionRemaining(state, state.mornye_backoff_until) : 0;
    const seconds = Math.max(pauseCountdown(state), Math.ceil(backoff / 1000));
    if (!seconds && state.mornye_validation_required) return "Valida la sessione Mornye dalle Impostazioni per riprovare.";
    return seconds ? `Sessione Mornye sospesa per ${formatSeconds(seconds)}` : "Sessione Mornye sospesa";
  }
  if (state.can_retry) return "Puoi riprovare il download.";
  const seconds = pauseCountdown(state);
  return seconds ? `Download sospesi per ${formatSeconds(seconds)}` : "Download sospesi";
}

function circuitWaitText(state) {
  return state.waits.map(({ providers, until }) => {
    const names = providers.map(provider => providerNames[provider] || provider).join(", ");
    const remaining = suspensionRemaining(state, until);
    return remaining ? `${names} · ${formatSeconds(Math.ceil(remaining / 1000))}`
      : `${names} · in attesa di Mornye`;
  }).join(" · ");
}

async function refreshSuspension(entries, key, path) {
  const previous = entries.get(key);
  if (previous?.pending) return;
  const controller = new AbortController();
  const entry = { ...previous, pending: controller };
  const generation = suspensionGeneration;
  const started = performance.now();
  const wallStarted = Date.now();
  entries.set(key, entry);
  try {
    const state = await request(path, { signal: controller.signal, cache: "no-store" });
    if (entries.get(key) === entry && generation === suspensionGeneration
        && performance.now() - started < 10000
        && Math.abs(Date.now() - wallStarted - (performance.now() - started)) < 2000) {
      entries.set(key, withLocalDeadlines(state));
    }
  } catch {
    // A later poll or the next foreground event will refresh the last confirmed state.
  } finally {
    if (entries.get(key) === entry) {
      entries.set(key, { ...previous, pending: null, nextCheck: performance.now() + 30000 });
    }
  }
}

async function refreshMenuSuspension(format) {
  if (!confirmDialog.open || currentSettings.service !== "proxi-mornye") return;
  await refreshSuspension(menuSuspensions, format, `/api/download/suspensions?format=${format}`);
  renderMenuSuspensions();
  scheduleSuspensionTick();
}

function renderMenuSuspensions() {
  if (!confirmDialog.open) return;
  const formats = confirmDialog.dataset.dolbyAtmos === "true" ? ["flac", "atmos"] : ["flac"];
  const blocked = (format) => format === "flac" && Boolean(menuSuspensions.get(format)?.blocked);
  for (const button of confirmDialog.querySelectorAll("[data-choose-format]")) {
    const format = button.dataset.chooseFormat;
    button.disabled = downloadSubmitting || !confirmTrackNumbers.length || blocked(format)
      || (format === "atmos" && currentSettings.service !== "proxi-mornye");
  }
  const yes = confirmDialog.querySelector("#formatConfirmYes");
  if (yes) yes.disabled = downloadSubmitting || blocked(confirmPendingFormat || "flac");
  const mainNotice = confirmDialog.querySelector("#downloadPauseNotice");
  const pickerNotice = confirmDialog.querySelector("#formatPauseNotice");
  if (mainNotice) {
    const seconds = state => state?.blocked ? pauseCountdown(state) : 0;
    const countdown = seconds => `Download sospesi per ${formatSeconds(seconds)}`;
    const timers = formats.map(format => [format, seconds(menuSuspensions.get(format))])
      .filter(([, duration]) => Number.isFinite(duration) && duration > 0);
    const separate = new Set(timers.map(([, duration]) => duration)).size > 1;
    const lines = (separate ? timers : timers.slice(0, 1)).map(([format, duration]) =>
      `${separate ? (format === "flac" ? "FLAC · " : "Atmos · ") : ""}${countdown(duration)}`);
    mainNotice.hidden = !lines.length;
    mainNotice.textContent = lines.join("\n");
    if (pickerNotice) {
      const remaining = seconds(menuSuspensions.get(confirmPendingFormat));
      pickerNotice.hidden = !remaining || !Number.isFinite(remaining);
      pickerNotice.textContent = pickerNotice.hidden ? "" : countdown(remaining);
    }
  }
}

function updateSuspensionDisplay() {
  renderMenuSuspensions();
  for (const [id, state] of activeCircuitWaits) {
    const counter = document.querySelector(`[data-job="${id}"] [data-job-circuit]`);
    if (counter) counter.textContent = circuitWaitText(state);
  }
  for (const [id, state] of pausedJobs) {
    const row = document.querySelector(`[data-job="${id}"]`);
    const counter = row?.querySelector("[data-job-pause]");
    if (counter) counter.textContent = downloadPausedText(state);
    const retry = row?.querySelector('[data-job-action="retry"]');
    if (retry) retry.disabled = !state.can_retry || jobActions.has(id);
  }
}

function scheduleSuspensionTick() {
  if (suspensionTimer !== null || document.hidden) return;
  const menuHasPauses = [...menuSuspensions.values()].some((state) => state.sources?.length);
  if (!pausedJobs.size && !activeCircuitWaits.size && !(confirmDialog.open && menuHasPauses)) return;
  suspensionTimer = setTimeout(() => {
    suspensionTimer = null;
    if (document.hidden) return;
    const now = performance.now();
    const due = (state) => now >= (state.nextCheck || 0) && !state.pending && (
      Math.abs(Date.now() - state.wallChecked - (now - state.checked)) > 2000
      || state.sources?.some((entry) => entry.until > state.server_time && !suspensionRemaining(state, entry.until))
      || now - state.checked >= 30000
    );
    if (confirmDialog.open) {
      for (const [format, state] of menuSuspensions) {
        if (state.sources?.length && due(state)) refreshMenuSuspension(format);
      }
    }
    for (const [id, state] of pausedJobs) {
      if (!jobActions.has(id) && due(state) && !activeJobs.has(id)) refreshPausedJob(id);
    }
    updateSuspensionDisplay();
    scheduleSuspensionTick();
  }, 1000);
}

async function refreshPausedJob(id) {
  if (!pausedJobs.has(id)) return;
  await refreshSuspension(pausedJobs, id, `/api/jobs/${id}/pause`);
  updateSuspensionDisplay();
}

function resyncSuspensions() {
  if (document.hidden) {
    suspensionGeneration += 1;
    suspensionLastResume = -Infinity;
    clearTimeout(suspensionTimer);
    clearTimeout(suspensionResumeTimer);
    suspensionTimer = suspensionResumeTimer = null;
    for (const entries of [pausedJobs, menuSuspensions]) {
      for (const state of entries.values()) state.pending?.abort();
    }
    return;
  }
  if (suspensionResumeTimer !== null || performance.now() - suspensionLastResume < 300) return;
  suspensionResumeTimer = setTimeout(() => {
    suspensionResumeTimer = null;
    if (document.hidden) return;
    suspensionLastResume = performance.now();
    suspensionGeneration += 1;
    for (const entries of [pausedJobs, menuSuspensions]) {
      for (const [key, state] of entries) {
        state.pending?.abort();
        entries.set(key, { ...state, pending: null, can_retry: false });
      }
    }
    for (const id of pausedJobs.keys()) {
      if (!jobActions.has(id)) refreshPausedJob(id);
    }
    if (confirmDialog.open) {
      refreshMenuSuspension("flac");
      if (confirmDialog.dataset.dolbyAtmos === "true") refreshMenuSuspension("atmos");
    }
    updateSuspensionDisplay();
    scheduleSuspensionTick();
  }, 80);
}

document.addEventListener("visibilitychange", resyncSuspensions);
for (const event of ["pageshow", "focus", "online"]) {
  window.addEventListener(event, resyncSuspensions);
}

function atmosConfirmationText(item, selectedCount) {
  const status = item?.atmos_status || (item?.dolby_atmos ? "available" : "unknown");
  const hint = {
    available: "Atmos rilevato. La disponibilità verrà confermata durante il download.",
    unavailable: "Atmos probabilmente assente. Il tentativo potrebbe non trovare tracce compatibili.",
  }[status] || "Atmos non verificato. Il download potrebbe fallire.";
  const partial = item?.kind === "album" || item?.tracks?.length > 1 || selectedCount > 1
    ? " Potrebbero essere scaricate soltanto alcune tracce dell’album." : "";
  return `${hint} Saranno salvati solo file con JOC verificato.${partial}`;
}

function openFormatPickerOverlay(format) {
  confirmPendingFormat = format;
  confirmDialog.querySelector("#formatConfirmText").textContent = format === "atmos"
    ? atmosConfirmationText(confirmSheetItem, confirmTrackNumbers.length)
    : "Sei sicuro di voler scaricare in FLAC?";
  confirmDialog.querySelector("#formatSheetOverlay").hidden = false;
  confirmDialog.querySelector(".sheet-scroll").inert = true;
  renderMenuSuspensions();
  confirmDialog.querySelector("#formatConfirmNo").focus({ preventScroll: true });
}

function closeFormatPickerOverlay() {
  const overlay = confirmDialog.querySelector("#formatSheetOverlay");
  const source = confirmDialog.querySelector(`[data-choose-format="${confirmPendingFormat}"]`);
  confirmPendingFormat = null;
  if (overlay) overlay.hidden = true;
  confirmDialog.querySelector(".sheet-scroll").inert = false;
  source?.focus({ preventScroll: true });
}

/** Submit the user's explicit confirmation and start polling the new download. */
async function startDownload(audioFormat = "flac") {
  if (!confirmCandidate || downloadSubmitting || (audioFormat === "flac" && menuSuspensions.get(audioFormat)?.blocked)) return;
  if (!confirmTrackNumbers.length) {
    showToast("Seleziona almeno una traccia.");
    return;
  }
  const generation = confirmPanelGeneration;
  downloadSubmitting = true;
  renderMenuSuspensions();
  const artwork = confirmDialog.querySelector(".hero-image").dataset.art;
  const button = confirmDialog.querySelector(`[data-choose-format="${audioFormat}"]`);
  button.setAttribute("aria-busy", "true");
  try {
    const result = await request(`/api/candidates/${confirmCandidate}/download`, {
      method: "POST",
      body: JSON.stringify({
        track_numbers: confirmTrackNumbers,
        format: audioFormat === "atmos" ? "atmos" : "flac",
        requester: typeof deviceProfile === "undefined" ? undefined : {
          name: deviceProfile.name, deviceId: deviceProfile.deviceId,
        },
      }),
    });
    showToast("Download avviato sul server.");
    showNewDownload(result, artwork);
  } catch (error) {
    if (confirmDialog.open && generation === confirmPanelGeneration && Array.isArray(error.detail?.tracks)) {
      for (const update of error.detail.tracks) {
        const track = confirmSheetTracks?.find(track => track.number === update.number);
        if (!track) continue;
        Object.assign(track, update);
        if (libraryRevision) ownershipRevisions.set(track, libraryRevision);
        paintSheetTrackOwnership(track);
      }
      const allOwned = confirmSheetTracks?.every(isOwned) === true;
      confirmDialog.dataset.allOwned = String(allOwned);
      syncModalTrackSelection(allOwned);
    }
    showToast(error.message);
  } finally {
    downloadSubmitting = false;
    button.removeAttribute("aria-busy");
    if (button.isConnected) renderMenuSuspensions();
  }
}


function showNewDownload({ id, job }, artwork) {
  if (activeMusicRoute?.panel) {
    const { panel: dismissed, ...route } = activeMusicRoute;
    activeMusicRoute = route;
    history.replaceState({ proxi: route }, "");
  }
  if (confirmDialog.open) {
    confirmDialog.close();
    unlockBodyScroll();
  }
  navigate("downloads");
  activeJobs.add(id);
  updateBadge();
  const row = renderJob(job, artwork);
  row.classList.add("is-new");
  setTimeout(() => row.classList.remove("is-new"), 1600);
  requestAnimationFrame(() => {
    if (screen !== "downloads") return;
    const rect = row.getBoundingClientRect();
    if (rect.top < 0 || rect.top > innerHeight * .55) {
      row.scrollIntoView({ behavior: reducedMotion.matches ? "auto" : "smooth", block: "start" });
    }
  });
  void refreshQueue();
}

function applyJobBrowserStatus(job) {
  if (!(job.browser_snapshot < lastAccessStatus.browser_snapshot)) {
    applyAccessState({
      ...lastAccessStatus,
      browser_snapshot: job.browser_snapshot,
      cloudflare_required: Boolean(job.cloudflare_required),
      vnc_ready: Boolean(job.vnc_ready),
      remote_browser_url: job.remote_browser_url || lastAccessStatus.remote_browser_url,
    });
  }
}

function updateJob(job, notify = true) {
  applyJobBrowserStatus(job);
  if (job.status === "downloading" && job.circuit_wait?.waits?.length) {
    activeCircuitWaits.set(job.id, withLocalDeadlines(job.circuit_wait));
    scheduleSuspensionTick();
  } else {
    activeCircuitWaits.delete(job.id);
  }
  if (job.status === "paused" || (job.status === "downloading" && job.pause)) {
    pausedJobs.set(job.id, withLocalDeadlines(job.pause));
    scheduleSuspensionTick();
  } else {
    pausedJobs.delete(job.id);
  }
  renderJob(job);
  if (!["complete", "partial", "error", "cancelled", "paused"].includes(job.status)) return;
  activeJobs.delete(job.id);
  updateBadge();
  if (!notify) return;
  if (job.status === "complete" || job.status === "partial") {
    invalidateStore();
    void Promise.allSettled([loadRecent(), loadAccessStatus()]);
    const partial = job.status === "partial" || Object.values(job.tracks || {}).some((track) => track.phase === "error");
    showToast(partial ? "Download parziale. Alcune tracce non sono state pubblicate."
      : job.format === "atmos" ? job.logs?.at(-1) || "Download completato." : "Download completato.");
  } else if (job.status === "error") {
    showToast(jobErrorMessage(job));
    loadAccessStatus();
  }
}

let queueRevision = -1;
let queueStream;
let queuePoll;
let queueRefresh;
let deferredQueueSnapshot;
const queueStates = new Map();
// The POST response may arrive before a deferred SSE/poll snapshot of the old run.
const retryGenerations = new Map();

function applyQueue(snapshot) {
  if (!Array.isArray(snapshot.jobs) || snapshot.revision <= queueRevision) return;
  if (jobActions.size) {
    if (!deferredQueueSnapshot || snapshot.revision > deferredQueueSnapshot.revision) {
      deferredQueueSnapshot = snapshot;
    }
    return;
  }
  if (snapshot.jobs.some(job => (job.generation || 0) < (retryGenerations.get(job.id) || 0))) return;
  deferredQueueSnapshot = undefined;
  queueRevision = snapshot.revision;
  retryGenerations.clear();
  const ids = new Set(snapshot.jobs.map(job => job.id));
  for (const id of queueStates.keys()) {
    if (ids.has(id)) continue;
    document.querySelector(`[data-job="${id}"]`)?.remove();
    [queueStates, pausedJobs, activeCircuitWaits, activeJobs].forEach(collection => collection.delete(id));
  }
  for (const job of snapshot.jobs) {
    const previous = queueStates.get(job.id);
    queueStates.set(job.id, job.status);
    if (["queued", "downloading", "cancelling"].includes(job.status)) activeJobs.add(job.id);
    updateJob(job, previous !== undefined && previous !== job.status);
  }
  const focused = document.activeElement;
  const groups = [
    [document.querySelector("#activeJobList"), snapshot.jobs.filter(job => isActiveDownload(job.status))],
    [document.querySelector("#jobList"), [
      ...snapshot.jobs.filter(job => job.status === "queued"),
      ...snapshot.jobs.filter(job => job.status !== "queued" && !isActiveDownload(job.status)).reverse(),
    ]],
  ];
  for (const [list, jobs] of groups) {
    const queued = jobs.filter(job => job.status === "queued");
    let next = list.firstElementChild;
    for (const job of jobs) {
      const row = list.querySelector(`[data-job="${job.id}"]`);
      if (row !== next) list.insertBefore(row, next);
      next = row.nextElementSibling;
      const index = queued.indexOf(job);
      const up = row.querySelector('[data-job-action="up"]');
      const down = row.querySelector('[data-job-action="down"]');
      if (up) up.setAttribute("aria-disabled", String(index <= 0));
      if (down) down.setAttribute("aria-disabled", String(index < 0 || index === queued.length - 1));
    }
  }
  if (focused?.isConnected && document.activeElement !== focused && focused.closest("#activitySection")) {
    focused.focus({ preventScroll: true });
  }
  document.querySelector("#activeDownloadsHeading").hidden = !groups[0][1].length;
  document.querySelector("#emptyJobs").hidden = Boolean(groups[1][1].length);
  followDownloadLink();
  updateBadge();
}

function refreshQueue() {
  if (!queueRefresh) {
    queueRefresh = request("/api/jobs").then(applyQueue).catch(() => {}).finally(() => {
      queueRefresh = undefined;
    });
  }
  return queueRefresh;
}

function connectQueue() {
  void refreshQueue();
  if (typeof EventSource === "function") {
    queueStream = new EventSource("/api/jobs/events");
    queueStream.onmessage = event => applyQueue(JSON.parse(event.data));
    queueStream.onopen = () => {
      clearInterval(queuePoll);
      queuePoll = undefined;
    };
    queueStream.onerror = startQueuePolling;
  } else {
    startQueuePolling();
  }
}

function startQueuePolling() {
  if (queuePoll === undefined) queuePoll = setInterval(refreshQueue, 1800);
}

function atmosIssueMessage(code) {
  return {
    confirmed_unavailable: "Il provider ha confermato l’indisponibilità Atmos.",
    apple_unavailable: "Apple Music ha confermato che questa traccia non è disponibile in Dolby Atmos.",
    delivery_failed: "Il provider non ha consegnato il flusso Dolby Atmos richiesto.",
    not_installed: "Estensione del provider non installata.",
    media_not_found: "Il provider non ha trovato il contenuto audio richiesto.",
    not_found: "Il provider ha restituito una risorsa non trovata.",
    temporary_gateway: "Il servizio del provider ha avuto un errore temporaneo.",
    rate_limited: "Il provider ha limitato le richieste.",
    suspended: "Il provider è temporaneamente sospeso.",
    authentication: "L’autenticazione presso il provider non è riuscita.",
    verification: "La verifica richiesta dal provider non è riuscita.",
    access_required: "Il provider richiede un’autorizzazione aggiuntiva.",
    timeout: "Il provider non ha risposto in tempo.",
    quality_unknown: "Il provider non ha consegnato la qualità richiesta.",
    resolution: "Non è stato possibile verificare l’identità della pubblicazione.",
    invalid_joc: "Il file ricevuto non ha superato la verifica Dolby Atmos JOC.",
    validation: "Il file ricevuto non ha superato la validazione.",
    integrity: "Il file è incompleto o danneggiato.",
    finalization: "Finalizzazione locale non riuscita.",
    local_io: "Errore locale di lettura o scrittura.",
    mixed: "I tentativi presso i provider hanno avuto esiti diversi.",
  }[code] || "Trasferimento Atmos non riuscito.";
}

function jobErrorMessage(job) {
  if (job.format === "atmos") {
    const code = job.atmos_outcome?.code;
    if (job.status === "error" && code === "confirmed_unavailable") {
      return "Ops, ci siamo sbagliati! Questo brano non è disponibile in Dolby Atmos";
    }
    if (code && code !== "confirmed_unavailable") return atmosIssueMessage(code);
    if (job.verification_status === "failed") return atmosIssueMessage("verification");
    return "Download Dolby Atmos non riuscito. Consulta i dettagli.";
  }
  if (job.format === "flac" && /\bHTTP\s+429\b/i.test(job.error || "")) return "Il provider ha limitato le richieste (HTTP 429).";
  if (job.format === "flac" && /\bHTTP\s+503\b/i.test(job.error || "")) return "Il servizio del provider è temporaneamente indisponibile (HTTP 503).";
  if (job.verification_status === "failed") return "La verifica automatica non è riuscita.";
  if (/quality_unavailable|no_atmos_stream/.test(job.error || "")) return "La qualità richiesta non è disponibile.";
  return "Download non riuscito. Consulta i dettagli.";
}

async function actOnJob(button) {
  const row = button.closest("[data-job]");
  if (!row) return;
  const id = row.dataset.job;
  const action = button.dataset.jobAction;
  if (jobActions.has(id) || button.getAttribute("aria-disabled") === "true") return;
  if (action === "cancel" && !window.confirm("Annullare il download?")) return;
  jobActions.add(id);
  button.disabled = true;
  try {
    if (action === "remove") {
      await request(`/api/jobs/${id}`, { method: "DELETE" });
      row.remove();
      queueStates.delete(id);
    } else if (action === "up" || action === "down") {
      await request(`/api/jobs/${id}/move/${action}`, { method: "POST" });
    } else {
      const result = await request(`/api/jobs/${id}/${action}`, { method: "POST" });
      if (action === "retry") {
        retryGenerations.set(id, result.job.generation || 0);
        pausedJobs.delete(id);
        activeCircuitWaits.delete(id);
      }
      if (action === "retry" && result.job.status === "queued") showNewDownload(result);
      else if (action === "retry") updateJob(result.job);
      else updateJob(result);
    }
  } catch (error) {
    showToast(error.message);
    if (action === "retry" && pausedJobs.has(id)) refreshPausedJob(id);
  } finally {
    jobActions.delete(id);
    if (!jobActions.size && deferredQueueSnapshot) applyQueue(deferredQueueSnapshot);
    void refreshQueue();
    button.disabled = false;
  }
}

const mornyeFlacProgressByJob = new Map();

function mornyeFlacProgress(job) {
  if (job.format !== "flac" || job.service !== "proxi-mornye") return null;
  // FLAC marks the whole provider batch as finalizing. Only tracks with a
  // completed transfer count at that stage, before validation confirms files.
  const received = Object.values(job.tracks || {}).filter(track => track.transferred ||
    ["transferred", "converting", "validated", "publishing", "complete", "owned"].includes(track.phase)).length;
  const progress = Math.max(received, mornyeFlacProgressByJob.get(job.id) ?? 0);
  mornyeFlacProgressByJob.set(job.id, progress);
  return progress;
}

function currentJobTrack(job, previous) {
  const ids = [...new Set((job.track_numbers || Object.keys(job.tracks || {})).map(String))];
  const c = job.tracks || {};
  const transferred = ids.filter(id => ["transferred", "complete"].includes(c[id]?.phase)
    || (c[id]?.phase !== "queued" && c[id]?.transferred));
  const downloading = ids.filter(id => c[id]?.phase === "downloading");
  const validating = ids.find(id => ["finalizing", "converting", "publishing"].includes(c[id]?.phase));
  const pending = ids.find(id => ["waiting", "queued"].includes(c[id]?.phase));
  const key = downloading.includes(previous) ? previous : downloading[0]
    || validating || pending
    || (previous && c[previous] && c[previous].phase !== "queued" ? previous : transferred.at(-1));
  const track = c[key];
  const phase = {
    queued: "In coda", paused: "Sospeso", cancelling: "Annullamento…",
  }[job.status] || (job.publishing ? "Pubblicazione dei file"
    : track?.phase === "downloading" ? "Download in corso"
    : ["publishing", "converting", "waiting", "queued"].includes(track?.phase) ? track.status
    : validating ? "Finalizzazione e verifica"
    : track?.phase === "transferred" ? "Trasferita" : "In attesa");
  const downloadingProgress = job.status === "downloading" && track?.phase === "downloading";
  const transferring = !job.publishing && (downloadingProgress ||
    (["queued", "downloading"].includes(job.status) && ["queued", "waiting"].includes(track?.phase)));
  const flacProgress = mornyeFlacProgress(job);
  return {
    key: key || "",
    attempt: track?.attempt || 0,
    eta: downloadingProgress ? etaLabel(track.eta_seconds) : "",
    title: track?.title || track?.label?.replace(/^\d+\.\s+/, "") || (job.kind !== "album" ? job.title : phase),
    total: ids.length,
    album: job.kind === "album" || ids.length > 1,
    flacProgress,
    transferred: flacProgress ?? job.summary?.transferred ?? transferred.length,
    phase,
    transferring,
    percent: downloadingProgress && Number.isFinite(track.progress) ? track.progress : null,
    speed: downloadingProgress ? speedLabel(track.bytes_per_second) : "",
    provider: downloadProvider(track?.provider),
  };
}

function renderActiveTrack(row, frame) {
  const layer = row.querySelector(".job-playing-track");
  const changed = Boolean(layer.dataset.track) && (layer.dataset.track !== frame.key ||
    layer.dataset.attempt !== String(frame.attempt));
  layer.dataset.attempt = frame.attempt;
  if (changed && typeof layer.getAnimations === "function" && typeof layer.animate === "function") {
    layer.getAnimations().forEach(animation => animation.cancel());
    row.querySelector(".job-outgoing-track")?.remove();
    if (!reducedMotion.matches) {
      const outgoing = layer.cloneNode(true);
      outgoing.classList.add("job-outgoing-track");
      outgoing.setAttribute("aria-hidden", "true");
      layer.after(outgoing);
      outgoing.animate([
        { opacity: 1, transform: "translateY(0) scale(1)" },
        { opacity: 0, transform: "translateY(-65%) scale(.91)" },
      ], { duration: 430, easing: "cubic-bezier(.22,.74,.24,1)", fill: "forwards" }).onfinish = () => outgoing.remove();
      layer.animate([
        { opacity: 0, transform: "translateY(65%) scale(.91)" },
        { opacity: 1, transform: "translateY(0) scale(1)" },
      ], { duration: 460, easing: "cubic-bezier(.22,.74,.24,1)" });
    }
  }
  layer.dataset.track = frame.key;
  layer.querySelector(".job-playing-title").textContent = frame.title;
  layer.querySelector(".job-playing-phase").textContent = frame.phase === frame.title ? "" : frame.phase;
  const meter = layer.querySelector(".download-meter");
  meter.setAttribute("aria-hidden", String(!frame.transferring));
  if (changed) meter.replaceChildren(document.createElement("span"));
  meter.classList.toggle("indeterminate", frame.transferring && frame.percent === null);
  if (frame.percent === null) meter.removeAttribute("aria-valuenow");
  else meter.setAttribute("aria-valuenow", frame.percent);
  meter.querySelector("span").style.transform = frame.transferring && frame.percent === null
    ? "" : `scaleX(${(frame.percent ?? 0) / 100})`;
  const detail = layer.querySelector(".job-playing-detail");
  detail.textContent = [frame.provider, frame.speed, frame.eta, frame.percent === null ? "" : `${frame.percent}%`].filter(Boolean).join(" · ");
  row.querySelector(".job-playing-counter").textContent = frame.album
    ? `${frame.transferred}/${frame.total}` : "";
}

function renderActiveJob(row, job) {
  const album = job.kind === "album" || job.track_numbers?.length > 1;
  if (row.dataset.generation !== String(job.generation || 0)) {
    row.removeAttribute("data-active-card");
    row.removeAttribute("data-finished");
    row.dataset.generation = job.generation || 0;
  }
  if (!row.hasAttribute("data-active-card")) {
    row.terminalKey = undefined;
    row.setAttribute("data-active-card", "");
    row.innerHTML = `
      <div class="job-active-heading">
        ${album ? `<strong>${escapeHtml(job.title)}</strong>` : ""}
        <span>${escapeHtml(job.artist)}</span>
        <span data-requester hidden></span>
      </div>
      <div class="job-active-card${album ? " has-track-counter" : ""}">
        <div class="job-active-art">${artworkMarkup(row.dataset.artwork, job.title)}</div>
        <div class="job-active-motion">
          <div class="job-playing-track" aria-live="off">
            <div class="job-playing-body">
              <strong class="job-playing-title"></strong>
              <div class="download-meter" role="progressbar" aria-label="Trasferimento traccia"><span></span></div>
              <div class="job-playing-meta"><span class="job-playing-phase"></span><span class="job-playing-detail"></span></div>
            </div>
          </div>
        </div>
        ${album ? '<span class="job-playing-counter" aria-label="Trasferimenti completati"></span>' : '<span class="job-playing-counter" hidden></span>'}
      </div>
      <label class="album-progress" hidden><span></span><progress max="100"></progress></label>
      <p class="job-warning" hidden><span data-job-pause></span></p>
      <p class="job-warning" data-circuit-warning hidden>Provider temporaneamente indisponibile. Mornye è in attesa. <span data-job-circuit></span></p>
      <p class="job-verification" hidden></p>
      <div class="job-actions">
        <button class="text-button queue-order" type="button" data-job-action="up" aria-label="Sposta su nella coda">↑</button>
        <button class="text-button queue-order" type="button" data-job-action="down" aria-label="Sposta giù nella coda">↓</button>
        <button class="text-button" type="button" data-job-action="retry" hidden>Riprova download</button>
        <button class="text-button" type="button" data-job-action="cancel">Annulla download</button>
      </div>
      <details class="job-details download-tracks"><summary>Tracce</summary><ol></ol></details>
      <details class="job-details download-logs" hidden><summary>Dettagli</summary><pre class="job-log"></pre></details>`;
  }
  const requester = row.querySelector("[data-requester]");
  requester.hidden = !job.requester_name;
  requester.textContent = job.requester_name ? `Richiesto da ${job.requester_name}` : "";
  const frame = currentJobTrack(job, row.querySelector(".job-playing-track").dataset.track);
  renderActiveTrack(row, frame);
  const albumProgress = row.querySelector(".album-progress");
  albumProgress.hidden = !album;
  if (album) {
    const tracks = Object.values(job.tracks);
    if (frame.flacProgress !== null) {
      const percent = frame.total ? Math.floor(100 * frame.transferred / frame.total) : 0;
      albumProgress.firstElementChild.textContent = `Trasferite, validate o già presenti · ${frame.transferred}/${frame.total} · ${percent}%`;
      albumProgress.lastElementChild.value = percent;
    } else {
      const received = tracks.filter(t => (t.phase !== "queued" && t.transferred) || ["transferred", "validated", "publishing", "complete", "owned"].includes(t.phase)).length;
      const validated = tracks.filter(t => ["validated", "publishing", "complete", "owned"].includes(t.phase)).length;
      const percent = received < tracks.length ? Math.floor(100 * received / tracks.length) : null;
      const label = received === tracks.length && received
        ? (validated === received ? "Pubblicazione" : `Verifica · ${validated}/${received} pronte`)
        : `Trasferite o già presenti · ${received}/${tracks.length}`;
      albumProgress.firstElementChild.textContent = percent === null ? label : `${label} · ${percent}%`;
      if (percent === null) albumProgress.lastElementChild.removeAttribute("value");
      else albumProgress.lastElementChild.value = percent;
    }
  }
  const paused = pausedJobs.get(job.id);
  const warning = row.querySelector(".job-warning");
  const circuit = activeCircuitWaits.get(job.id);
  const circuitWarning = row.querySelector("[data-circuit-warning]");
  circuitWarning.hidden = !circuit;
  if (circuit) circuitWarning.querySelector("[data-job-circuit]").textContent = circuitWaitText(circuit);
  warning.hidden = !paused;
  if (paused) warning.querySelector("[data-job-pause]").textContent = downloadPausedText(paused);
  const verification = row.querySelector(".job-verification");
  verification.textContent = jobVerificationMessage(job) || "";
  verification.hidden = Boolean(paused) || !verification.textContent;
  const retry = row.querySelector('[data-job-action="retry"]');
  retry.hidden = !paused || job.status !== "paused";
  retry.disabled = !paused?.can_retry || jobActions.has(job.id);
  const cancel = row.querySelector('[data-job-action="cancel"]');
  cancel.hidden = job.status === "cancelling" || job.can_cancel === false;
  cancel.disabled = jobActions.has(job.id);
  const logs = jobLogText(job);
  row.querySelector(".download-logs").hidden = !logs;
  row.querySelectorAll(".queue-order").forEach(button => { button.hidden = job.status !== "queued"; });
  renderDownloadTracks(row, job);
  row.querySelector(".job-log").textContent = logs;
  return row;
}

function jobVerificationMessage(job) {
  return {
    complete: "Verifica completata",
    failed: "Verifica fallita",
    backoff: "Verifica sospesa temporaneamente",
  }[job.verification_status];
}

function jobLogText(job) {
  const atmos = (job.atmos_outcome?.attempts || []).flatMap(({ provider, issues }) =>
    [...new Set(issues.map(({ code, http }) =>
      `${provider} — ${atmosIssueMessage(code)}${http ? ` (HTTP ${http})` : ""}`))]);
  return [...(job.logs || []), ...atmos, job.error, job.browser_error, job.browser_viewer_reason].filter(Boolean).join("\n");
}

const isActiveDownload = status => !["queued", "complete", "partial", "error", "cancelled"].includes(status);
const downloadProvider = provider => provider ? (providerNames[provider] || providerNames[`ext:${provider}`] || provider) : "";

function etaLabel(seconds) {
  return Number.isFinite(seconds) && seconds > 0
    ? `≈ ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}` : "";
}

function speedLabel(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "";
  return bytes >= 1024 ** 2 ? `${(bytes / 1024 ** 2).toFixed(1)} MiB/s` : `${Math.round(bytes / 1024)} KiB/s`;
}

function renderDownloadTracks(row, job) {
  const panel = row.querySelector(".download-tracks");
  const list = panel.querySelector("ol");
  const tracks = Object.values(job.tracks || {});
  panel.hidden = !tracks.length;
  if (list.children.length !== tracks.length) {
    list.replaceChildren(...tracks.map(() => {
      const item = document.createElement("li");
      item.innerHTML = '<strong></strong><span></span><progress max="100"></progress>';
      return item;
    }));
  }
  tracks.forEach((track, index) => {
    const [title, status, bar] = list.children[index].children;
    title.textContent = track.label || track.title;
    const transferring = track.phase === "downloading" && job.status === "downloading";
    status.textContent = [track.status, track.audio_quality, downloadProvider(track.provider),
      track.attempt > 1 ? `Tentativo ${track.attempt}` : "",
      transferring && Number.isFinite(track.progress) ? `${track.progress}%` : "",
      transferring && speedLabel(track.bytes_per_second), transferring && etaLabel(track.eta_seconds)
    ].filter(Boolean).join(" · ");
    bar.setAttribute("aria-label", track.title || track.label || "Traccia");
    const waiting = ["queued", "downloading"].includes(job.status) && ["queued", "waiting"].includes(track.phase);
    bar.hidden = !waiting && !transferring && !["finalizing", "converting", "publishing", "complete"].includes(track.phase);
    if (track.phase === "complete") bar.value = 100;
    else if (transferring && Number.isFinite(track.progress)) bar.value = track.progress;
    else bar.removeAttribute("value");
  });
}

let linkedDownload;
function followDownloadLink() {
  const id = new URLSearchParams(location.hash.split("?")[1]).get("job");
  if (screen !== "downloads" || !id || id === linkedDownload || !/^[a-zA-Z0-9_-]+$/.test(id)) return;
  const row = document.querySelector(`#activitySection [data-job="${id}"]`);
  if (!row) return;
  linkedDownload = id;
  row.tabIndex = -1;
  row.focus({ preventScroll: true });
  row.scrollIntoView({ block: "nearest" });
}

/** Update the download queue with status, progress bars, and recent log lines. */
function renderJob(job, artwork) {
  const section = document.querySelector("#activitySection");
  const list = document.querySelector(isActiveDownload(job.status) ? "#activeJobList" : "#jobList");
  section.hidden = false;
  let row = section.querySelector(`[data-job="${job.id}"]`);
  if (!row) {
    list.querySelector(".empty-state")?.remove();
    row = document.createElement("article");
    row.className = "job-row";
    row.dataset.job = job.id;
    list.prepend(row);
  }
  if (row.parentElement !== list) list.append(row);
  if (artwork || job.artwork_url) row.dataset.artwork = artwork || job.artwork_url;
  if (!["complete", "partial", "error", "cancelled"].includes(job.status)) {
    row.dataset.state = job.status;
    return renderActiveJob(row, job);
  }
  const terminalKey = JSON.stringify([job.status, job.tracks, job.error, job.logs]);
  if (row.terminalKey === terminalKey) return row;
  row.terminalKey = terminalKey;
  row.removeAttribute("data-active-card");
  const cover = row.querySelector(".artwork-frame");
  const allTracks = Object.values(job.tracks || {});
  const completed = job.summary?.published ?? allTracks.filter((track) => track.phase === "complete").length;
  const missing = job.summary?.missing ?? allTracks.length - completed;
  const finalizing = allTracks.some((track) => track.phase === "finalizing");
  const terminal = ["complete", "partial", "error", "cancelled"].includes(job.status);
  const paused = pausedJobs.get(job.id);
  row.toggleAttribute("data-finished", terminal);
  const status = ({
    queued: "In coda",
    downloading: finalizing ? "Finalizzazione" : "Download in corso",
    complete: missing ? "Parziale" : "Completato",
    partial: "Album scaricato parzialmente",
    error: "Non riuscito",
    paused: "Sospeso",
    cancelling: "Annullamento…",
    cancelled: "Annullato",
  })[job.status] || job.status;
  const albumProgress = allTracks.length > 1
    ? job.summary && job.status !== "cancelled"
      ? ` · ${completed} salvate · ${job.summary.missing} mancanti${job.summary.owned ? ` · ${job.summary.owned} già presenti` : ""}`
      : ` · ${completed}/${allTracks.length} tracce`
    : "";
  const previousTicks = new Set([...row.querySelectorAll("[data-complete]")].map(el => el.dataset.complete));
  row.dataset.state = job.status === "complete" && missing ? "partial" : job.status;
  const tracks = allTracks.map((track, index) => {
    const unpublished = ["error", "partial"].includes(job.status) && !["complete", "owned"].includes(track.phase);
    const phase = unpublished ? "error" : track.phase;
    const number = Object.keys(job.tracks || {})[index];
    const appleUnavailable = (job.atmos_outcome?.attempts || []).some(attempt =>
      attempt.provider === "ext:apple-music" && attempt.confirmed && attempt.tracks?.[number]?.code === "confirmed_unavailable");
    const deliveryFailed = (job.atmos_outcome?.attempts || []).some(attempt =>
      attempt.tracks?.[number]?.issues?.some(entry => entry.code === "delivery_failed"));
    const label = ({
      error: appleUnavailable ? atmosIssueMessage("apple_unavailable") :
        deliveryFailed ? atmosIssueMessage("delivery_failed") : "File non pubblicato", finalizing: "Finalizzazione", transferred: "Trasferito",
      validated: "Validata", validation_failed: "Validazione non riuscita",
    })[phase] || track.status;
    const tick = phase === "complete"
      ? `<span data-complete="${index}" class="job-track-tick${previousTicks.has(String(index)) ? "" : " just-completed"}" aria-hidden="true">✓</span> ` : "";
    return `<div class="job-track"><div class="job-track-heading"><span>${escapeHtml(track.label)}</span><span class="job-track-status${phase === "error" ? (terminal ? " is-error" : " is-warning") : ""}">${tick}${escapeHtml([label, phase === "complete" && track.audio_quality].filter(Boolean).join(" · "))}</span></div></div>`;
  }).join("");
  const verification = jobVerificationMessage(job);
  const logs = escapeHtml(jobLogText(job));
  const detailsOpen = row.querySelector("details")?.open ? " open" : "";
  row.innerHTML = `
    <div class="job-header">
      <div class="job-identity"><div><strong>${escapeHtml(job.title)}</strong>
        <p>${escapeHtml(job.artist)}${job.format === "atmos" ? " · Dolby Atmos" : job.format === "flac" ? " · FLAC" : ""}</p>
      </div></div>
      <span class="job-status">${escapeHtml(status + albumProgress)}${job.status === "complete" && !missing ? " · 100%" : ""}</span>
    </div>
    ${allTracks.length > 1 ? `<div class="download-meter album-meter"><span style="transform:scaleX(${(completed + (job.summary?.owned || 0)) / allTracks.length})"></span></div>` : ""}
    ${paused
      ? `<p class="job-warning"><span data-job-pause>${escapeHtml(downloadPausedText(paused))}</span></p>`
      : job.status === "partial" && job.suspended_providers?.length
        ? '<p class="job-warning">Verifica temporaneamente sospesa per alcune sorgenti.</p>'
      : verification ? `<p class="job-verification">${escapeHtml(verification)}</p>` : ""}
    ${tracks}
    ${job.status === "error" ? `<p class="job-error">${escapeHtml(jobErrorMessage(job))}</p>` : ""}
    ${job.status === "partial" && job.atmos_outcome && !job.suspended_providers?.length
      ? `<p class="job-warning">${escapeHtml(jobErrorMessage(job))}</p>` : ""}
    <div class="job-actions">
      ${["partial", "error"].includes(job.status) ? `<button class="text-button" type="button" data-job-action="retry" data-partial-retry>Riprova brani mancanti</button>` : ""}
      ${paused ? `<button class="text-button" type="button" data-job-action="retry"${paused.can_retry ? "" : " disabled"}>Riprova download</button>` : ""}
      ${terminal
        ? '<button class="text-button" type="button" data-job-action="remove">Rimuovi</button>'
        : job.status !== "cancelling" && job.can_cancel !== false
          ? '<button class="text-button" type="button" data-job-action="cancel">Annulla download</button>' : ""}
    </div>
    ${logs ? `<details class="job-details"${detailsOpen}><summary>Dettagli</summary><pre class="job-log">${logs}</pre></details>` : ""}`;
  const identity = row.querySelector(".job-identity");
  if (cover) identity.prepend(cover);
  else if (row.dataset.artwork) identity.insertAdjacentHTML("afterbegin", artworkMarkup(row.dataset.artwork));
  return row;
}

/** Load and display the twelve newest completed downloads. */
async function loadRecent() {
  const payload = await request("/api/recent");
  const list = document.querySelector("#recentList");
  if (!payload.downloads.length) {
    list.innerHTML = '<p class="empty-state">La raccolta è pronta per il primo ascolto.</p>';
    return;
  }
  list.innerHTML = payload.downloads.map((item) => `<article class="recent-row">
    ${artworkMarkup(item.artwork_url, item.title)}<div><p class="recent-title">${escapeHtml(item.title)}</p>
    <p class="recent-meta">${escapeHtml(item.artist)}${item.album ? ` · ${escapeHtml(item.album)}` : ""}${item.files.length ? ` · ${item.files.length} file` : ""}</p>
    ${item.requester_name ? `<p class="recent-meta">Scaricato da ${escapeHtml(item.requester_name)}</p>` : ""}</div>
    <time class="recent-date" datetime="${new Date(item.created_at * 1000).toISOString()}">${new Date(item.created_at * 1000).toLocaleDateString("it-IT", { day: "numeric", month: "short" })}</time>
  </article>`).join("");
}

/** Open settings and refresh their values from the API. */
async function openSettings() {
  try {
    await loadSettings();
    document.querySelector("#profileSettingsName").value = typeof deviceProfile === "undefined" ? "" : deviceProfile.name;
    document.querySelector("#profileSettingsStatus").textContent = "";
    settingsDialog.showModal();
    void prepareNotifications();
    document.querySelector("#settingsMessage").textContent = "";
    await syncPrepareStatus();
  } catch (error) {
    showToast(error.message);
  }
}

let browserTestToken = null;
let browserTestTimer;

async function closeBrowserTest() {
  clearTimeout(browserTestTimer);
  const token = browserTestToken;
  browserTestToken = null;
  const viewer = document.querySelector("#browserTestViewer");
  viewer.hidden = true;
  viewer.removeAttribute("src");
  document.querySelector("#stopBrowserTest").hidden = true;
  if (!token) return;
  try {
    await request(`/api/access/browser-test/${token}`, { method: "DELETE", keepalive: true });
  } catch (error) {
    showToast(error.message);
  } finally {
    document.querySelector("#startBrowserTest").disabled = false;
  }
}

async function startBrowserTest() {
  const button = document.querySelector("#startBrowserTest");
  const message = document.querySelector("#settingsMessage");
  button.disabled = true;
  message.textContent = "Avvio del browser virtuale...";
  try {
    const test = await request("/api/access/browser-test", { method: "POST" });
    browserTestToken = test.token;
    if (!settingsDialog.open) {
      await closeBrowserTest();
      return;
    }
    const viewer = document.querySelector("#browserTestViewer");
    viewer.src = test.url;
    viewer.hidden = false;
    document.querySelector("#stopBrowserTest").hidden = false;
    message.textContent = "";
    browserTestTimer = setTimeout(closeBrowserTest, 120000);
  } catch (error) {
    message.textContent = error.message;
    button.disabled = false;
  }
}

/** Save settings after the backend verifies the mounted destination. */
async function saveSettings(event) {
  event.preventDefault();
  const message = document.querySelector("#settingsMessage");
  const previousService = currentSettings.service;
  const previousFolder = currentSettings.music_folder;
  const previousStorage = currentSettings.storage;
  message.textContent = "Salvataggio...";
  try {
    const updated = await request("/api/settings", {
      method: "PUT",
      body: JSON.stringify({
        service: document.querySelector("#serviceSelect").value,
        music_folder: document.querySelector("#musicFolder").value,
        storage: document.querySelector("#storageDefault").value,
      }),
    });
    applySettings(updated);
    settingsDialog.close();
    showToast("Impostazioni salvate.");
    if (currentSettings.service !== previousService) {
      clearSearchResultsUI();
      loadAccessStatus();
    }
    if (currentSettings.service !== previousService || currentSettings.music_folder !== previousFolder || currentSettings.storage !== previousStorage) {
      loadStoreDiscover({ refresh: true });
    }
  } catch (error) {
    message.textContent = error.message;
  }
}

/** Update the settings modal UI from the live session-preparation state. */
function renderPrepareState(state) {
  const button = document.querySelector("#prepareAccess");
  const message = document.querySelector("#settingsMessage");
  const remoteBox = document.querySelector("#remoteBrowserBox");
  if (!button) return;
  button.disabled = Boolean(state.running);
  button.textContent = state.running ? "Attendi..." : "Prepara";
  remoteBox.hidden = !state.vnc_ready;
  if (state.message && (state.running || state.status === "error" || state.status === "ready")) {
    message.textContent = state.message;
  }
}

/** Poll /api/session-status while Chromium + noVNC preparation is running. */
async function syncPrepareStatus() {
  clearTimeout(accessPollTimer);
  try {
    const state = await request("/api/session-status");
    applyAccessState(state);
    if (state.running) {
      accessPollTimer = setTimeout(syncPrepareStatus, 1200);
    } else if (state.status === "ready" || state.ready) {
      loadStoreDiscover({ refresh: true });
    }
  } catch (error) {
    document.querySelector("#settingsMessage").textContent = error.message;
    document.querySelector("#prepareAccess").disabled = false;
    document.querySelector("#prepareAccess").textContent = "Prepara";
  }
}

/** Run lucidadl's browser-based Cloudflare preparation with on-demand noVNC access. */
async function prepareAccess() {
  const button = document.querySelector("#prepareAccess");
  const message = document.querySelector("#settingsMessage");
  button.disabled = true;
  button.textContent = "Attendi...";
  message.textContent = "Avvio del browser remoto in corso...";
  try {
    const state = await request("/api/access/prepare", { method: "POST" });
    applyAccessState(state);
    if (state.running) {
      accessPollTimer = setTimeout(syncPrepareStatus, 800);
    } else if (state.ready) {
      loadStoreDiscover({ refresh: true });
    }
  } catch (error) {
    message.textContent = error.message;
    button.disabled = false;
    button.textContent = "Prepara";
  }
}

let mornyeManualState = {};
let mornyeManualTimer;
let mornyeManualBusy = false;

function applyMornyeManualState(state) {
  if (!Number.isFinite(state.revision) || !state.results || state.revision <= (mornyeManualState.revision ?? -1)) return;
  const previous = mornyeManualState;
  mornyeManualState = state;
  const button = document.querySelector("#mornyeManualStart");
  const status = document.querySelector("#mornyeManualStatus");
  const modal = document.querySelector("#mornyeManualModal");
  const progress = document.querySelector("#mornyeManualProgress");
  const viewer = document.querySelector("#mornyeManualViewer");
  const form = document.querySelector("#mornyeManualGrantForm");
  const input = document.querySelector("#mornyeManualGrant");
  const error = document.querySelector("#mornyeManualError");
  const cancel = document.querySelector("#mornyeManualCancel");
  const labels = Object.entries(state.results).map(([provider, result]) => {
    const label = {valid: "valida", failed: "fallita", pending: "da validare"}[result];
    return `${providerNames[provider] || provider} · ${label}`;
  }).join(", ");
  const seconds = Math.max(0, Math.ceil((state.until - state.server_time)));
  const summary = [state.message, labels, seconds ? `Pausa per ${formatSeconds(seconds)}` : ""].filter(Boolean).join(" · ");
  status.textContent = summary;
  button.disabled = mornyeManualBusy || state.active || ["valid", "backoff", "unavailable"].includes(state.stage);
  if (state.step !== previous.step || state.request_id !== previous.request_id) {
    input.value = "";
    error.textContent = "";
  }
  if (state.active) {
    const current = state.current.map(provider => providerNames[provider] || provider).join(", ");
    const remaining = Math.max(0, Math.ceil(state.record_until - state.server_time));
    progress.textContent = [current, summary, remaining ? `Tempo rimasto ${formatSeconds(remaining)}` : ""]
      .filter(Boolean).join(" · ");
    viewer.hidden = form.hidden = !state.viewer;
    if (state.viewer) {
      const params = new URLSearchParams({ autoconnect: "true", resize: "scale",
        path: `vnc/websockify?verification=${state.step}` });
      viewer.href = `/vnc/vnc.html?${params}`;
    } else {
      viewer.removeAttribute("href");
    }
    cancel.disabled = state.stage === "exchange";
    modal.hidden = false;
    if (!modal.open) modal.showModal();
  } else {
    if (modal.open) modal.close();
    modal.hidden = true;
    input.value = "";
    if (previous.active && previous.request_id === state.request_id) {
      showToast(summary);
      for (const id of pausedJobs.keys()) void refreshPausedJob(id);
    }
  }
}

async function pollMornyeManual() {
  clearTimeout(mornyeManualTimer);
  try {
    applyMornyeManualState(await request("/api/access/mornye", { cache: "no-store" }));
  } catch {
    // A disconnected dashboard never cancels the shared validation.
  } finally {
    clearTimeout(mornyeManualTimer);
    mornyeManualTimer = setTimeout(pollMornyeManual, mornyeManualState.active ? 1000 : 5000);
  }
}

function bindMornyeManual() {
  const trigger = document.querySelector("#mornyeManualStart");
  const status = document.querySelector("#mornyeManualStatus");
  const modal = document.querySelector("#mornyeManualModal");
  const error = document.querySelector("#mornyeManualError");
  trigger.addEventListener("click", async () => {
    if (mornyeManualBusy) return;
    mornyeManualBusy = trigger.disabled = true;
    try {
      applyMornyeManualState(await request("/api/access/mornye", { method: "POST" }));
    } catch (failure) {
      status.textContent = failure.message;
    } finally {
      mornyeManualBusy = false;
      trigger.disabled = mornyeManualState.active || ["valid", "backoff", "unavailable"].includes(mornyeManualState.stage);
      void pollMornyeManual();
    }
  });
  document.querySelector("#mornyeManualGrantForm").addEventListener("submit", async event => {
    event.preventDefault();
    const input = document.querySelector("#mornyeManualGrant");
    const value = input.value;
    input.value = "";
    const step = mornyeManualState.step;
    if (!step || !mornyeManualState.viewer) return;
    error.textContent = "";
    try {
      await request(`/api/access/mornye/grant/${step}`, {
        method: "POST", headers: { "Content-Type": "text/plain" }, body: value,
      });
    } catch (failure) {
      if (step === mornyeManualState.step) error.textContent = failure.message;
    }
    void pollMornyeManual();
  });
  const cancel = async () => {
    const id = mornyeManualState.request_id;
    if (!mornyeManualState.active || mornyeManualState.stage === "exchange") return;
    try {
      applyMornyeManualState(await request(`/api/access/mornye/${id}`, { method: "DELETE" }));
    } catch (failure) {
      if (id === mornyeManualState.request_id) error.textContent = failure.message;
    }
  };
  document.querySelector("#mornyeManualCancel").addEventListener("click", cancel);
  modal.addEventListener("cancel", event => { event.preventDefault(); void cancel(); });
  void pollMornyeManual();
}

/** Bind dashboard, Store, carousel, and audio mini-player events. */
function bindEvents() {
  document.addEventListener("error", handleArtworkFailure, true);

  for (const form of [searchForm, dedicatedForm]) {
    form.addEventListener("submit", event => {
      event.preventDefault();
      searchMusic(form.elements.query.value.trim());
    });
  }

  document.querySelector("#clearSearchBtn").addEventListener("click", () => {
    clearSearchResultsUI();
    catalogInput.value = "";
    catalogInput.focus();
  });

  document.querySelectorAll(".source-pill").forEach((pill) => {
    pill.addEventListener("click", () => switchSource(pill.dataset.service));
  });

  document.querySelector("#settingsOpen").addEventListener("click", openSettings);
  document.querySelector("#settingsClose").addEventListener("click", () => settingsDialog.close());
  document.querySelector("#settingsCancel").addEventListener("click", () => settingsDialog.close());
  document.querySelector("#settingsForm").addEventListener("submit", saveSettings);
  document.querySelector("#startBrowserTest").addEventListener("click", startBrowserTest);
  document.querySelector("#stopBrowserTest").addEventListener("click", closeBrowserTest);
  settingsDialog.addEventListener("close", closeBrowserTest);
  window.addEventListener("pagehide", closeBrowserTest);
  document.querySelector("#prepareAccess").addEventListener("click", prepareAccess);
  document.querySelector("#topbarPrepareBtn").addEventListener("click", prepareAccess);
  document.querySelector("#bannerPrepareBtn").addEventListener("click", prepareAccess);

  confirmDialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    if (confirmPendingFormat) closeFormatPickerOverlay();
    else closeConfirmModal();
  });
  confirmDialog.addEventListener("click", (event) => {
    if (confirmDialog.classList.contains("is-leaving")) return;
    if (event.target.closest("[data-music-artist], [data-music-panel], [data-music-search]")) return;
    const formatOverlay = confirmDialog.querySelector("#formatSheetOverlay");
    if (formatOverlay && !formatOverlay.hidden) {
      if (
        event.target === formatOverlay ||
        event.target.closest("#formatConfirmNo")
      ) {
        closeFormatPickerOverlay();
        return;
      }
      if (event.target.closest("#formatConfirmYes")) {
        const chosen = confirmPendingFormat || "flac";
        closeFormatPickerOverlay();
        startDownload(chosen);
        return;
      }
    }
    if (event.target === confirmDialog || event.target.closest("#rejectDownload")) {
      event.preventDefault();
      event.stopPropagation();
      closeConfirmModal();
      return;
    }
    const formatButton = event.target.closest("[data-choose-format]");
    if (formatButton) {
      if (formatButton.disabled) return;
      const format = formatButton.dataset.chooseFormat;
      if (currentSettings.service === "proxi-mornye") {
        openFormatPickerOverlay(format);
      } else {
        startDownload("flac");
      }
      return;
    }
    const bulk = event.target.closest("#sheetToggleSelectAll, #sheetClearSelection");
    if (bulk) {
      confirmDialog.querySelectorAll(".track-choice:not(:disabled)").forEach(choice => {
        choice.checked = bulk.id === "sheetToggleSelectAll";
      });
      syncModalTrackSelection(confirmDialog.dataset.allOwned === "true");
      return;
    }
    const pick = event.target.closest(".track-pick");
    if (pick && !event.target.closest("button, input")) {
      pick.querySelector(".track-choice").click();
      return;
    }
    const playBtn = event.target.closest(".track-mini-play");
    if (playBtn) {
      event.preventDefault();
      event.stopPropagation();
      toggleAudioPreview({
        key: playBtn.dataset.previewKey,
        title: playBtn.dataset.title,
        artist: playBtn.dataset.artist,
        artwork_url: playBtn.dataset.artwork,
        preview_url: playBtn.dataset.previewUrl,
        navigation: readMusicAttribute(playBtn, "musicContext")?.navigation,
      });
    }
  });
  confirmDialog.addEventListener("change", (event) => {
    if (!confirmIsInteractiveAlbum) return;
    if (event.target.matches(".track-choice")) {
      syncModalTrackSelection(confirmDialog.dataset.allOwned === "true");
    }
  });
  confirmDialog.addEventListener("close", () => {
    if (confirmDialog.open) return;
    albumPreviewRequest?.abort();
    albumPreviewRequest = null;
    confirmSheetTracks = null;
    confirmSheetItem = null;
    void refreshVisibleOwnership();
    document.querySelector(".dock").after(miniPlayer);
    document.body.append(toast);
    entrances.get(confirmDialog.querySelector("#confirmTracks"))?.disconnect();
    albumMotion?.cancel();
    albumMotion = null;
    albumExit?.cancel();
    albumExit = null;
    confirmDialog.classList.remove("is-leaving");
    unlockBodyScroll();
  });

  // Artist carousel manual navigation + auto-advance pause on interaction
  const carouselEl = document.querySelector("#artistCarousel");
  const artistStageEl = document.querySelector("#artistStage");
  const latestSectionEl = document.querySelector("#latestReleasesSection");

  document.querySelector("#artistPrev").addEventListener("click", () => {
    pauseArtistCarousel();
    selectArtist(activeArtistIndex - 1);
    scheduleResumeArtistCarousel(4000);
  });
  document.querySelector("#artistNext").addEventListener("click", () => {
    pauseArtistCarousel();
    selectArtist(activeArtistIndex + 1);
    scheduleResumeArtistCarousel(4000);
  });

  carouselEl.addEventListener("click", (event) => {
    if (suppressCarouselClick) {
      suppressCarouselClick = false;
      return;
    }
    const card = event.target.closest(".artist-card");
    if (!card) return;
    pauseArtistCarousel();
    const idx = Number(card.dataset.artistIndex);
    const artist = storeArtists[idx];
    if (idx !== activeArtistIndex) selectArtist(idx);
    else if (artist?.name) openMusicArtist(artist);
    scheduleResumeArtistCarousel(4000);
  });

  carouselEl.addEventListener("keydown", (event) => {
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      pauseArtistCarousel();
      selectArtist(activeArtistIndex - 1);
      scheduleResumeArtistCarousel(4000);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      pauseArtistCarousel();
      selectArtist(activeArtistIndex + 1);
      scheduleResumeArtistCarousel(4000);
    }
  });

  // Interactive touch drag on artist carousel following the finger in real time
  const CAROUSEL_SNAP_MS = 260;
  const getCarouselStepWidth = () => Math.min(216, Math.max(132, innerWidth * .4)) * .78;
  let dragFrame = 0;
  let touchStartX = null;
  let touchStartY = null;
  let touchStartTime = 0;
  let lastTouchX = 0;
  let lastTouchTime = 0;
  let touchVelocity = 0;
  let touchDeltaX = 0;
  let touchProgress = 0;
  let isDraggingCarousel = false;
  let isSnapAnimating = false;
  let snapFinishTimer = null;

  const getCardStyleForOffset = (offset) => {
    const d = Math.min(4, Math.abs(offset));
    const at = stops => {
      const i = Math.min(3, Math.floor(d));
      return stops[i] + (stops[i + 1] - stops[i]) * (d - i);
    };
    const x = Math.sign(offset) * at([0,78,99,118,144]);
    const angle = -Math.sign(offset) * at([0,16,25,32,36]);
    return {
      transform: `translateX(${x}%) rotateY(${angle}deg) scale(${at([1,.81,.68,.57,.5])})`,
      opacity: at([1,.91,.55,.25,0]),
      zIndex: 5 - Math.round(d),
    };
  };

  let dragCards = [];
  const applyCarouselProgress = (progress) => {
    dragCards.forEach(card => {
      const slot = Number(card.dataset.slotOffset);
      Object.assign(card.style, getCardStyleForOffset(slot + progress));
      const offset = slot + progress;
      card.style.setProperty("--glow", Math.max(0, 1 - Math.abs(offset)));
      card.style.setProperty("--name-left", Math.min(1, Math.max(offset, 0)) * 100 + "%");
      card.style.setProperty("--name-right", Math.min(1, Math.max(-offset, 0)) * 100 + "%");
    });
  };

  const clearCarouselInlineStyles = () => {
    dragCards.forEach((card) => {
      card.style.transform = "";
      card.style.opacity = "";
      card.style.zIndex = "";
      card.style.removeProperty("--glow");
      card.style.removeProperty("--name-left");
      card.style.removeProperty("--name-right");
    });
  };

  const finishCarouselDrag = () => {
    if (touchStartX === null) return;
    const totalDt = Math.max(1, performance.now() - touchStartTime);
    const finalVelocity = touchVelocity !== 0 ? touchVelocity : touchDeltaX / totalDt;
    const finalDeltaX = touchDeltaX;
    const finalProgress = touchProgress;
    touchStartX = null;
    touchStartY = null;
    touchDeltaX = 0;
    touchProgress = 0;
    touchVelocity = 0;

    if (!isDraggingCarousel) {
      scheduleResumeArtistCarousel(4000);
      return;
    }
    isDraggingCarousel = false;

    const isFastFlick = Math.abs(finalVelocity) > 0.25 && Math.abs(finalDeltaX) > 12;
    let targetProgress = 0;
    if (storeArtists.length > 1) {
      if (finalProgress < -0.18 || (isFastFlick && finalVelocity < 0)) {
        targetProgress = -1; // Drag left -> next artist (+1)
      } else if (finalProgress > 0.18 || (isFastFlick && finalVelocity > 0)) {
        targetProgress = 1; // Drag right -> previous artist (-1)
      }
    }

    let nextIndex = activeArtistIndex;
    if (targetProgress !== 0) {
      suppressCarouselClick = true;
      setTimeout(() => {
        suppressCarouselClick = false;
      }, CAROUSEL_SNAP_MS + 40);

      const total = storeArtists.length;
      const step = targetProgress < 0 ? 1 : -1;
      nextIndex = ((activeArtistIndex + step) % total + total) % total;
    }

    cancelAnimationFrame(dragFrame);
    dragFrame = 0;
    isSnapAnimating = true;
    artistStageEl.classList.remove("is-dragging");
    artistStageEl.classList.add("is-snapping");
    applyCarouselProgress(targetProgress);

    clearTimeout(snapFinishTimer);
    snapFinishTimer = setTimeout(() => {
      // Synchronously hand off inline drag styles to [data-pos] CSS rules without re-triggering transitions.
      artistStageEl.classList.add("is-dragging");
      artistStageEl.classList.remove("is-snapping");
      if (targetProgress !== 0 && storeArtists.length > 0) {
        activeArtistIndex = nextIndex;
        updateArtistPositionsOnly();
        loadStoreSection("latest");
      }
      clearCarouselInlineStyles();
      dragCards = [];
      void artistStageEl.offsetWidth;
      artistStageEl.classList.remove("is-dragging");
      isSnapAnimating = false;
      scheduleResumeArtistCarousel(4000);
    }, CAROUSEL_SNAP_MS);
  };

  artistStageEl.addEventListener("touchstart", (event) => {
    pauseArtistCarousel();
    if (event.touches.length !== 1 || isSnapAnimating) return;
    const now = performance.now();
    touchStartX = event.touches[0].clientX;
    touchStartY = event.touches[0].clientY;
    touchStartTime = now;
    lastTouchX = touchStartX;
    lastTouchTime = now;
    touchVelocity = 0;
    touchDeltaX = 0;
    touchProgress = 0;
    isDraggingCarousel = false;
  }, { passive: true });

  artistStageEl.addEventListener("touchmove", (event) => {
    if (touchStartX === null || touchStartY === null || event.touches.length !== 1) return;
    const currentX = event.touches[0].clientX;
    const currentY = event.touches[0].clientY;
    const dx = currentX - touchStartX;
    const dy = currentY - touchStartY;
    if (!isDraggingCarousel) {
      if (Math.abs(dx) > 6 && Math.abs(dx) > Math.abs(dy)) {
        isDraggingCarousel = true;
        dragCards = [...artistStageEl.querySelectorAll(".artist-card")].filter(card => Math.abs(Number(card.dataset.slotOffset)) <= 4);
        artistStageEl.classList.add("is-dragging");
      } else if (Math.abs(dy) > 10) {
        touchStartX = null;
        touchStartY = null;
        return;
      } else {
        return;
      }
    }
    if (event.cancelable) event.preventDefault();
    const now = performance.now();
    const dt = now - lastTouchTime;
    if (dt > 0) {
      touchVelocity = (currentX - lastTouchX) / dt;
    }
    lastTouchX = currentX;
    lastTouchTime = now;
    touchDeltaX = dx;
    touchProgress = Math.max(-1, Math.min(1, touchDeltaX / getCarouselStepWidth()));
    if (!dragFrame) dragFrame = requestAnimationFrame(() => {
      dragFrame = 0;
      applyCarouselProgress(touchProgress);
    });
  }, { passive: false });

  artistStageEl.addEventListener("touchend", finishCarouselDrag, { passive: true });
  artistStageEl.addEventListener("touchcancel", finishCarouselDrag, { passive: true });

  [carouselEl, latestSectionEl].forEach((zone) => {
    zone.addEventListener("pointerenter", pauseArtistCarousel);
    zone.addEventListener("pointerleave", () => {
      if (!isDraggingCarousel && !isSnapAnimating) scheduleResumeArtistCarousel(1800);
    });
    zone.addEventListener("touchstart", pauseArtistCarousel, { passive: true });
    zone.addEventListener("touchend", () => {
      if (!isDraggingCarousel && !isSnapAnimating) scheduleResumeArtistCarousel(3800);
    }, { passive: true });
    zone.addEventListener("scroll", () => {
      pauseArtistCarousel();
      if (!isDraggingCarousel && !isSnapAnimating) scheduleResumeArtistCarousel(3500);
    }, { passive: true });
  });

  // Recommended mode toggle + refresh + 3-page scroll dots
  document.querySelectorAll(".mode-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextMode = btn.dataset.mode === "random" ? "random" : "taste";
      if (nextMode === storeMode) return;
      storeMode = nextMode;
      document.querySelectorAll(".mode-pill").forEach((b) =>
        b.classList.toggle("is-active", b.dataset.mode === storeMode)
      );
      pendingStoreRefresh.delete("recommended");
      storeRetryAfter.delete("recommended");
      loadStoreSection("recommended");
    });
  });

  document.querySelector("#refreshStoreBtn").addEventListener("click", () => {
    for (const section of ["recommended", "artists"]) {
      pendingStoreRefresh.add(section);
      cancelStoreRequest(section);
      loadStoreSection(section);
    }
  });

  const recScroller = document.querySelector("#recommendedScroller");
  recScroller.addEventListener("scroll", () => {
    const width = recScroller.clientWidth || 1;
    const page = Math.round(recScroller.scrollLeft / width);
    document.querySelectorAll("#recommendedDots .page-dot").forEach((dot, idx) => {
      dot.classList.toggle("is-active", idx === page);
    });
  }, { passive: true });

  document.querySelector("#recommendedDots").addEventListener("click", (event) => {
    const dot = event.target.closest(".page-dot");
    if (!dot) return;
    const page = Number(dot.dataset.page);
    recScroller.scrollTo({
      left: page * recScroller.clientWidth,
      behavior: reducedMotion.matches ? "auto" : "smooth",
    });
  });

  // Store-wide click delegation (latest releases, recommended, random tracks)
  document.querySelector("#home").addEventListener("click", (event) => {
    if (event.target.closest("[data-music-artist]")) return;
    const playBtn = event.target.closest("[data-action='play']");
    if (playBtn) {
      event.stopPropagation();
      const item = storeItemMap.get(playBtn.dataset.itemId);
      if (item) {
        toggleAudioPreview({
          key: playBtn.dataset.previewKey,
          title: item.title,
          artist: item.artist,
          artwork_url: item.artwork_url,
          preview_url: item.preview_url,
          navigation: item.navigation,
        });
      }
      return;
    }

    const addBtn = event.target.closest("[data-action='quick-add']");
    if (addBtn) {
      event.stopPropagation();
      const item = storeItemMap.get(addBtn.dataset.itemId);
      if (item) quickDownloadItem(item, addBtn);
      return;
    }

    const inspectEl = event.target.closest("[data-action='inspect']");
    if (inspectEl) {
      const item = storeItemMap.get(inspectEl.dataset.itemId);
      if (item) openStoreAlbumModal(item, inspectEl);
    }
  });

  // Search results click & change delegation
  resultList.addEventListener("click", (event) => {
    if (event.target.closest("[data-music-artist], [data-music-panel]")) return;
    const playBtn = event.target.closest(".row-play-btn, .track-mini-play");
    if (playBtn) {
      event.stopPropagation();
      toggleAudioPreview({
        key: playBtn.dataset.previewKey,
        title: playBtn.dataset.title,
        artist: playBtn.dataset.artist,
        artwork_url: playBtn.dataset.artwork,
        preview_url: playBtn.dataset.previewUrl,
        navigation: readMusicAttribute(playBtn, "musicContext")?.navigation ||
          searchResultMap.get(playBtn.closest("[data-candidate]")?.dataset.candidate)?.navigation,
      });
      return;
    }
    const row = event.target.closest(".result-row");
    if (!row) return;
    if (event.target.closest(".confirm-start")) {
      openConfirmation(row);
      return;
    }
    if (event.target.closest(".reject-start")) {
      row.querySelector(".preview-panel")?.remove();
      return;
    }
    previewCandidate(row);
  });

  resultList.addEventListener("change", (event) => {
    const row = event.target.closest(".result-row");
    if (!row) return;
    if (event.target.matches(".select-all")) {
      row.querySelectorAll(".track-choice:not(:disabled)").forEach((choice) => {
        choice.checked = event.target.checked;
      });
    }
    if (event.target.matches(".select-all, .track-choice")) updateTrackSelection(row);
  });

  // Mini-player controls & audio element listeners
  miniPlayPause.addEventListener("click", () => {
    if (!currentPreview) return;
    if (previewAudio.paused) playCurrentPreview(currentPreview);
    else previewAudio.pause();
    syncPlayButtonsUI();
  });
  miniClose.addEventListener("click", stopAudioPreview);

  previewAudio.addEventListener("play", syncPlayButtonsUI);
  previewAudio.addEventListener("pause", syncPlayButtonsUI);
  previewAudio.addEventListener("ended", () => {
    miniProgressBar.style.width = "0%";
    miniPlayerTime.textContent = "0:30";
    syncPlayButtonsUI();
  });
  previewAudio.addEventListener("timeupdate", () => {
    const duration = Number.isFinite(previewAudio.duration) && previewAudio.duration > 0 ? previewAudio.duration : 30;
    const pct = Math.min(100, Math.max(0, (previewAudio.currentTime / duration) * 100));
    miniProgressBar.style.width = `${pct}%`;
    miniPlayerTime.textContent = formatSeconds(Math.max(0, duration - previewAudio.currentTime));
  });
  previewAudio.addEventListener("error", () => {
    const preview = currentPreview;
    if (preview && previewAudio.error && previewAudio.currentSrc === preview.source) handlePreviewError(preview);
  });
}

const tabs = [...document.querySelectorAll(".dock a")];
const offsets = new Map();
let screenMotion;

function navigate(next, reset = false) {
  if (next === screen) {
    if (reset) window.scrollTo(0, 0);
    return;
  }
  if (document.activeElement?.matches("input,textarea")) document.activeElement.blur();
  recordMusicScreen(next);
  offsets.set(screen, window.scrollY);
  if (screen === "artist-page") stopArtistRequests();
  screenMotion?.cancel();
  document.getElementById(screen).hidden = true;
  screen = next;
  document.body.dataset.screen = next;
  const panel = document.getElementById(next);
  panel.hidden = false;
  const banner = document.querySelector("#sessionBanner");
  if (next === "home") searchForm.before(banner);
  else if (next === "search") dedicatedForm.before(banner);
  else if (next !== "artist-page") document.querySelector("#activitySection").before(banner);
  for (const link of tabs) {
    if (link.hash === "#" + (next === "artist-page" ? "home" : next)) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  window.scrollTo(0, reset ? 0 : offsets.get(next) || 0);
  syncStoreVisibility();
  if (next === "home") void loadFollowedReleases();
  const entrance = next === "downloads" ? panel.querySelector("h1") : panel;
  if (!artistExit && !reducedMotion.matches && next !== "artist-page" && typeof entrance?.animate === "function") {
    screenMotion = entrance.animate([
      { opacity: .25, transform: "translateY(9px)" },
      { opacity: 1, transform: "none" },
    ], { duration: 290, easing: "cubic-bezier(.22,.74,.24,1)" });
    panel.querySelector("h1")?.animate([{ filter: "blur(3px)" }, { filter: "none" }], 230);
  }
}

function updateBadge() {
  const badge = document.querySelector("#jobBadge");
  badge.hidden = !activeJobs.size;
  badge.textContent = String(activeJobs.size);
  for (const button of document.querySelectorAll("[data-partial-retry]")) {
    button.disabled = jobActions.has(button.closest("[data-job]")?.dataset.job);
  }
}

function bindDock() {
  tabs.forEach(link => link.addEventListener("click", event => {
    event.preventDefault();
    navigate(link.hash.slice(1));
    if (screen === "search" && resultsSection.hidden) catalogInput.focus({ preventScroll: true });
  }));
  reducedMotion.addEventListener("change", startArtistAutoAdvance);
  bindHistory();
  bindMusicNavigation();
}

function observeSkeletons() {
  const visibility = new IntersectionObserver(entries => {
    for (const { target, isIntersecting } of entries) {
      if (target.isConnected) target.classList.toggle("shimmer-visible", isIntersecting);
    }
  });
  const register = (node, visible) => {
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    const update = element => {
      if (visible && element.isConnected) visibility.observe(element);
      else visibility.unobserve(element);
    };
    if (node.matches(".shimmer, .hero-image")) update(node);
    node.querySelectorAll(".shimmer, .hero-image").forEach(update);
  };
  const mutation = new MutationObserver(records => {
    for (const record of records) {
      record.removedNodes.forEach(node => register(node, false));
      record.addedNodes.forEach(node => register(node, true));
    }
  });
  for (const root of document.querySelectorAll("main, #confirmDialog")) {
    register(root, true);
    mutation.observe(root, { subtree: true, childList: true });
  }
  const syncPause = () => {
    document.body.classList.toggle("shimmer-paused", document.hidden);
    document.querySelector("main").classList.toggle("shimmer-covered", !!document.querySelector("dialog[open]"));
  };
  document.addEventListener("visibilitychange", syncPause);
  const dialogs = new MutationObserver(syncPause);
  document.querySelectorAll("dialog").forEach(dialog => dialogs.observe(dialog, { attributeFilter: ["open"] }));
  syncPause();
}

// Keep a short visual trace of the placeholders while fresh rows enter.
function fadeSkeletons(container) {
  const skip = () => {};
  if (reducedMotion.matches || document.hidden || !container.querySelector(".shimmer-visible")) return skip;
  const cells = [...container.querySelectorAll(".shimmer-visible")];
  const bounds = container.getBoundingClientRect();
  if (!cells.length || !bounds.width || !bounds.height) return skip;
  const scaleX = container.clientWidth / bounds.width;
  const scaleY = container.clientHeight / bounds.height;
  const layer = document.createElement("div");
  layer.className = "shimmer-exit";
  layer.setAttribute("aria-hidden", "true");
  for (const cell of cells) {
    const rect = cell.getBoundingClientRect();
    const style = getComputedStyle(cell);
    const ghost = document.createElement("i");
    Object.assign(ghost.style, {
      left: ((rect.left - bounds.left) * scaleX) + "px",
      top: ((rect.top - bounds.top) * scaleY) + "px",
      width: (rect.width * scaleX) + "px",
      height: (rect.height * scaleY) + "px",
      borderRadius: style.borderRadius,
      background: style.backgroundColor,
    });
    layer.append(ghost);
  }
  return () => {
    container.append(layer);
    layer.animate([{ opacity: .8 }, { opacity: 0 }], 180).onfinish = () => layer.remove();
  };
}

/** Initialize dashboard data and Store discovery. */
function openNotificationLink() {
  const [route, query] = location.hash.slice(1).split("?");
  if (route === "downloads") {
    navigate("downloads");
    followDownloadLink();
  } else if (route === "release") {
    void openFollowedReleaseLink(query);
  } else {
    linkedDownload = undefined;
    openedReleaseLink = undefined;
  }
}

async function initialize() {
  initSplash();
  const settingsReady = loadSettings();
  observeSkeletons();
  bindDock();
  prepareStoreSkeletons();
  watchStoreVisibility();
  document.querySelector("#activitySection").addEventListener("click", (event) => {
    const button = event.target.closest("[data-job-action]");
    if (button) actOnJob(button);
  });
  syncRemoteBrowserLinks();
  const cloudflareModalClose = document.querySelector("#cloudflareModalClose");
  const cloudflareModal = document.querySelector("#cloudflare-modal");
  if (cloudflareModalClose && cloudflareModal) {
    const dismissVerification = () => {
      cloudflareModalDismissed = true;
      if (cloudflareModal.open) cloudflareModal.close();
      cloudflareModal.hidden = true;
    };
    cloudflareModalClose.addEventListener("click", dismissVerification);
    cloudflareModal.addEventListener("cancel", (event) => {
      event.preventDefault();
      dismissVerification();
    });
  }
  bindEvents();
  bindMornyeManual();
  bindNotifications();
  if (typeof bindDeviceProfile === "function") bindDeviceProfile();
  window.addEventListener("hashchange", openNotificationLink);
  openNotificationLink();
  connectQueue();
  window.addEventListener("online", refreshQueue);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      void refreshQueue();
      if (screen === "home") void loadFollowedReleases();
    }
  });
  window.addEventListener("online", loadAccessStatus);
  window.addEventListener("offline", loadAccessStatus);
  setInterval(loadAccessStatus, 20000);
  settingsReady.then(() => loadStoreDiscover()).catch((error) => showToast(error.message));
  loadRecent().catch((error) => showToast(error.message));
  void loadFollowedReleases();
  loadAccessStatus();
}

initialize();
