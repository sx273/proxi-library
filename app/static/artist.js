/* Artist catalogue, musical links and the SPA's navigable views. */

const artistView = document.querySelector("#artist-page");
const musicSnapshots = new Map();
const artistSections = {
  latest: "Ultime uscite", albums: "Album", singles: "Singoli ed EP",
  discography: "Pubblicazioni", top: "Brani popolari", collaborations: "Collaborazioni", related: "Artisti simili",
};
let activeMusicRoute;
let musicRouteCounter = 0;
let restoringMusicRoute = false;
let artistState;
let artistRequest;
let artistObserver;
let artistPageObserver;
let artistEntrance = [];
let artistSearchRequest;
let searchedArtists = [];
let artistExit;
let artistBackPending = false;
let artistFrame;
let artistOwnershipVisible = [];

function musicDescriptor(item) {
  return Object.fromEntries(["id", "kind", "title", "artist", "album", "artwork_url", "identity", "navigation", "service"]
    .filter(key => item[key] !== undefined).map(key => [key, item[key]]));
}

function musicPanelKey(item) {
  const ref = item.navigation?.ref || {};
  return ref.id ? `${ref.catalog}:${item.kind}:${ref.id}` :
    item.identity?.catalog || item.id || JSON.stringify([item.kind, item.title, item.artist, item.album]);
}

function musicData(value) {
  return escapeHtml(JSON.stringify(value));
}

function musicArtistsMarkup(item) {
  const artists = item.navigation?.artists?.length ? item.navigation.artists : item.artist ? [{ name: item.artist }] : [];
  return artists.filter(artist => artist?.name).map(artist =>
    `<button type="button" class="music-link" data-music-artist="${musicData(artist)}">${escapeHtml(artist.name)}</button>`).join(", ");
}

function musicArtistHeading(link, label, size = "") {
  return `<button class="music-link ${size}" type="button" data-music-artist="${musicData(link)}">${escapeHtml(label)}</button>`;
}

function musicPanelLink(item, label) {
  return `<button class="music-link" type="button" data-music-panel="${musicData(musicDescriptor(item))}">${escapeHtml(label)}</button>`;
}

function readMusicAttribute(element, key) {
  try { return JSON.parse(element.dataset[key]); } catch { return null; }
}

function artistIdentityCopy(artist) {
  const count = artist.album_count;
  return `<span class="artist-identity-copy"><strong>${escapeHtml(artist.name)}</strong>${
    Number.isInteger(count) && count > 0 ? `<small>${count} album nel catalogo</small>` : ""
  }</span>`;
}

function renderSearchedArtists(artists) {
  searchedArtists = artists;
  const section = document.querySelector("#artistSearchResults");
  section.hidden = !artists.length;
  section.querySelector(".artist-search-list").innerHTML = artists.map(artist =>
    `<button type="button" class="artist-search-hit" data-music-artist="${musicData(artist)}">
      ${artistItemArt({ artwork_url: artist.picture_url })}${artistIdentityCopy(artist)}</button>`).join("");
}

function clearSearchedArtists() {
  artistSearchRequest?.abort();
  renderSearchedArtists([]);
}

async function searchArtists(query) {
  clearSearchedArtists();
  if (query.length < 2 || query.length > 160) return;
  const controller = new AbortController();
  artistSearchRequest = controller;
  try {
    const { artists } = await request(`/api/artists/resolve?name=${encodeURIComponent(query)}`, { signal: controller.signal });
    if (!controller.signal.aborted && artistSearchRequest === controller && screen === "search") {
      renderSearchedArtists(artists || []);
    }
  } catch {
    // Artist discovery is independent of album and track search.
  } finally {
    if (artistSearchRequest === controller) artistSearchRequest = null;
  }
}

function captureMusicRoute() {
  if (!activeMusicRoute) return;
  const scrollers = screen === "home" ? document.querySelectorAll("#home [id]") : [];
  const homeRails = {};
  for (const element of scrollers) {
    if (element.scrollLeft) homeRails[element.id] = element.scrollLeft;
  }
  const route = {
    ...activeMusicRoute,
    scroll: confirmDialog.open ? lockedScrollY : window.scrollY,
    artistIndex: activeArtistIndex,
    carouselArtist: storeArtists[activeArtistIndex]?.name,
    query: catalogInput.value,
    service: currentSettings.service,
  };
  if (route.panel && confirmSheetItem) route.panel = musicDescriptor(confirmSheetItem);
  const old = musicSnapshots.get(route.key);
  const snapshot = {
    route,
    homeRails,
    artist: screen === "artist-page" && artistState ? {
      ...artistState, loading: {}, errors: { ...artistState.errors },
      scrolls: Object.fromEntries([...artistView.querySelectorAll("[data-artist-rail]")]
        .map(rail => [rail.dataset.artistRail, rail.scrollLeft])),
    } : null,
    results: screen === "search" ? [...searchResultMap.values()] : null,
    artists: screen === "search" ? searchedArtists : null,
    artistSearchPending: screen === "search" && Boolean(artistSearchRequest),
    searchShown: screen === "search" && !resultsSection.hidden,
    preview: route.panel && confirmDialog.open ? (confirmSheetItem || old?.preview) : null,
    panelScroll: confirmDialog.open ? confirmDialog.querySelector(".sheet-scroll")?.scrollTop : 0,
    selected: confirmDialog.open ? [...confirmTrackNumbers] : null,
  };
  musicSnapshots.delete(route.key);
  musicSnapshots.set(route.key, snapshot);
  if (musicSnapshots.size > 5) musicSnapshots.delete(musicSnapshots.keys().next().value);
  if (history.state?.proxi?.key === route.key) history.replaceState({ proxi: route }, "");
  activeMusicRoute = route;
}

function pushMusicRoute(route) {
  captureMusicRoute();
  activeMusicRoute = { ...route, key: `${Date.now()}-${++musicRouteCounter}` };
  history.pushState({ proxi: activeMusicRoute }, "");
}

function recordMusicScreen(next) {
  if (!restoringMusicRoute && activeMusicRoute && activeMusicRoute.screen !== next) {
    clearArtistExit();
    pushMusicRoute({ screen: next });
  }
}

function recordMusicPanel(item) {
  if (!activeMusicRoute || restoringMusicRoute) return;
  if (activeMusicRoute.panel && musicPanelKey(activeMusicRoute.panel) === musicPanelKey(item)) return;
  pushMusicRoute({ screen, artist: activeMusicRoute.artist, collection: activeMusicRoute.collection, panel: musicDescriptor(item) });
}

function syncMusicPanelReference(item) {
  if (!activeMusicRoute?.panel) return;
  activeMusicRoute = { ...activeMusicRoute, panel: musicDescriptor(item) };
  history.replaceState({ proxi: activeMusicRoute }, "");
}

function dismissMusicPanel() {
  if (confirmDialog.open) {
    albumPreviewRequest?.abort();
    albumMotion?.cancel();
    albumExit?.cancel();
    albumExit = null;
    confirmDialog.close();
    confirmDialog.classList.remove("is-leaving");
    unlockBodyScroll();
  }
}

function withMusicRestoration(fn) {
  restoringMusicRoute = true;
  try { return fn(); } finally { restoringMusicRoute = false; }
}

function showArtist(artist, collection = "", snapshot = null, routeScroll = 0) {
  if (screen !== "artist-page") {
    withMusicRestoration(() => navigate("artist-page", true));
  }
  mountArtistPage(artist, collection, snapshot, routeScroll);
}

function openMusicArtist(artist, collection = "") {
  if (!artist?.name) return;
  clearArtistExit();
  if (screen === "artist-page" && !activeMusicRoute?.panel &&
      artistKey(artistState?.profile) === artistKey(artist) && (activeMusicRoute.collection || "") === collection) return;
  const snapshot = screen === "artist-page" && artistKey(artistState?.profile) === artistKey(artist)
    ? artistState : null;
  pushMusicRoute({ screen: "artist-page", artist, collection });
  dismissMusicPanel();
  showArtist(artist, collection, snapshot);
}

let panelBackPending = false;

function goBackMusicPanel() {
  if (panelBackPending) return true;
  if (!restoringMusicRoute && activeMusicRoute?.panel) {
    panelBackPending = true;
    albumPreviewRequest?.abort();
    history.back();
    return true;
  }
  return false;
}

function restoreMusicRoute(destination) {
  panelBackPending = false;
  captureMusicRoute();
  const cached = musicSnapshots.get(destination.key);
  const route = cached?.route || destination;
  activeMusicRoute = route;
  pendingSearch?.abort();
  artistSearchRequest?.abort();
  albumPreviewRequest?.abort();
  const sameView = isCurrentMusicView(route);
  if (!sameView) dismissMusicPanel();
  const correctProvider = !route.service || route.service === currentSettings.service;
  if (route.screen === "artist-page" && route.artist) {
    if (!sameView) {
      showArtist(route.artist, route.collection || "", cached?.artist, route.scroll);
    } else {
      window.scrollTo(0, route.scroll || 0);
    }
  } else {
    withMusicRestoration(() => navigate(route.screen, false));
    if (route.screen === "home" && Number.isInteger(route.artistIndex) && storeArtists.length) {
      const byName = storeArtists.findIndex(artist => artist.name === route.carouselArtist);
      const index = byName >= 0 ? byName : Math.min(route.artistIndex, storeArtists.length - 1);
      if (activeArtistIndex !== index) selectArtist(index);
      for (const [id, left] of Object.entries(cached?.homeRails || {})) {
        const rail = document.getElementById(id);
        if (rail) rail.scrollLeft = left;
      }
    }
    if (route.screen === "search" && correctProvider && route.query !== undefined) {
      catalogInput.value = route.query;
      if (cached?.searchShown) {
        renderSearchedArtists(cached.artists || []);
        if (cached.artistSearchPending) void searchArtists(route.query);
        searchResultMap.clear();
        for (const item of cached.results) searchResultMap.set(item.id, item);
        document.querySelector("#resultsTitle").textContent = route.query;
        document.querySelector("#resultCount").textContent = `${cached.results.length} TROVATI`;
        resultList.innerHTML = cached.results.length ? cached.results.map(resultMarkup).join("")
          : '<p class="empty-state">Nessun risultato. Prova con un’altra ricerca.</p>';
        resultsSection.hidden = false;
      } else if (route.query) {
        void searchMusic(route.query, { restoreScroll: route.scroll });
      } else {
        renderSearchedArtists([]);
        resultsSection.hidden = true;
      }
    }
    window.scrollTo(0, route.scroll || 0);
  }
  if (route.panel && correctProvider) {
    withMusicRestoration(() => openStoreAlbumModal(route.panel, null, cached?.preview, cached));
  } else if (sameView && confirmDialog.open) {
    closeConfirmModal({ fromHistory: true });
  }
  if (route.panel && !correctProvider) showToast("Il pannello appartiene alla sorgente precedente.");
  // Body scroll is locked while a sheet is open.
  if (!route.panel && !confirmDialog.open) window.scrollTo(0, route.scroll || 0);
  syncPlayButtonsUI();
  void refreshVisibleOwnership();
}

function isCurrentMusicView(route) {
  return screen === route.screen && (route.screen !== "artist-page" ||
    (artistKey(artistState?.requested) === artistKey(route.artist) &&
      artistState?.collection === (route.collection || "")));
}

function clearArtistExit() {
  if (!artistExit) return;
  const { layer, animation } = artistExit;
  artistExit = null;
  animation.cancel();
  layer.remove();
}

function showArtistExit() {
  if (reducedMotion.matches || typeof artistView.animate !== "function") return;
  const layer = document.createElement("div");
  layer.className = "artist-exit-layer";
  layer.inert = true;
  layer.setAttribute("aria-hidden", "true");
  const copy = artistView.cloneNode(true);
  copy.removeAttribute("id");
  copy.classList.add("artist-exit-copy");
  copy.querySelectorAll("[id]").forEach(node => node.removeAttribute("id"));
  copy.querySelector(".artist-picker")?.remove();
  layer.append(copy);
  document.body.append(layer);
  // Keep the outgoing viewport and its sticky bar independent of the restored scroll.
  layer.scrollTop = window.scrollY;
  const animation = animateSurfaceExit(layer);
  if (!animation) {
    layer.remove();
    return;
  }
  const exit = artistExit = { layer, animation };
  animation.finished.then(() => {
    if (artistExit === exit) clearArtistExit();
  }).catch(() => {});
}

function bindMusicNavigation() {
  // History stores references only. Older entries can be fetched again.
  activeMusicRoute = { screen: "home", key: `${Date.now()}-0` };
  history.scrollRestoration = "manual";
  history.replaceState({ proxi: activeMusicRoute }, "");
  window.addEventListener("popstate", event => {
    const route = event.state?.proxi;
    if (route && ["home", "search", "downloads", "history", "artist-page"].includes(route.screen)) {
      artistBackPending = false;
      clearArtistExit();
      if (albumExit && confirmDialog.open && !route.panel && !isCurrentMusicView(route)) {
        albumExit.finished.then(() => {
          if (history.state?.proxi?.key === route.key) restoreMusicRoute(route);
        }).catch(() => {});
        return;
      }
      if (screen === "artist-page" && !confirmDialog.open && !isCurrentMusicView(route)) {
        showArtistExit();
      }
      restoreMusicRoute(route);
    }
  });
  document.addEventListener("click", event => {
    const link = event.target.closest("[data-music-artist], [data-music-panel], [data-music-search]");
    if (!link || link.disabled) return;
    if (link.hasAttribute("data-music-artist")) {
      openMusicArtist(readMusicAttribute(link, "musicArtist"));
    } else if (link.hasAttribute("data-music-panel")) {
      const item = readMusicAttribute(link, "musicPanel");
      if (item) void openStoreAlbumModal(item);
    } else {
      const query = link.dataset.musicSearch;
      if (query) {
        pushMusicRoute({ screen: "search", query });
        dismissMusicPanel();
        void withMusicRestoration(() => searchMusic(query));
      }
    }
  });
  // Parent card and sheet handlers let the music links bubble to this delegate.
  window.addEventListener("scroll", artistScrollUpdate, { passive: true });
  artistView.addEventListener("click", event => {
    const viewAll = event.target.closest("[data-artist-collection]");
    const play = event.target.closest("[data-artist-play]");
    const follow = event.target.closest("[data-follow-artist]");
    if (follow) void changeArtistFollow(follow);
    else if (event.target.closest("[data-artist-back]")) returnFromArtist();
    else if (viewAll) openMusicArtist(artistState.profile, viewAll.dataset.artistCollection);
    else if (event.target.closest("[data-artist-sort]")) {
      artistState.oldestFirst = !artistState.oldestFirst;
      artistView.querySelector(".artist-collection-options").open = false;
      renderArtistSections();
    }
    else if (play) {
      const item = readMusicAttribute(play, "artistPlay");
      if (item) toggleAudioPreview({ ...item, key: play.dataset.previewKey });
    } else if (event.target.closest("[data-artist-next]")) {
      const part = event.target.closest("[data-artist-next]").dataset.artistNext;
      void loadArtistPart(part, artistState.next[part]);
    } else if (event.target.closest("[data-artist-retry]")) {
      const part = event.target.closest("[data-artist-retry]").dataset.artistRetry;
      if (part === "profile") mountArtistPage(artistState.requested, artistState.collection);
      else void loadArtistPart(part, artistState.next[part] ?? 0);
    }
  });
}

function artistTransition() {
  const groups = artistView.classList.contains("artist-compact")
    ? [[".artist-compact-title", "translateY(4px) scale(.98)", 2, 0],
       [".artist-sections", "translateY(8px)", 0, 22]]
    : [[".artist-hero-art", "translateY(9px) scale(1.035)", 4, 0],
       [".artist-heading, .artist-collection-title", "translateY(8px) scale(.98)", 3, 32],
       [".artist-sections", "translateY(11px)", 0, 55]];
  return groups.flatMap(([selector, transform, blur, delay]) => {
    const element = artistView.querySelector(selector);
    if (!element || element.getBoundingClientRect().top > innerHeight) return [];
    const moving = { opacity: .15, transform, ...(blur && { filter: `blur(${blur}px)` }) };
    const resting = { opacity: 1, transform: "none", ...(blur && { filter: "none" }) };
    return [element.animate([moving, resting], {
      duration: 300, delay,
      easing: "cubic-bezier(.22,.74,.24,1)",
      fill: "backwards",
    })];
  });
}

function returnFromArtist() {
  if (artistBackPending) return;
  artistBackPending = true;
  history.back();
}

function showArtistPicker(artists) {
  const state = artistState;
  const dialog = artistView.querySelector(".artist-picker");
  dialog.innerHTML = `
    <div class="artist-picker-surface">
      <header><div><h2 id="artistPickerTitle">Scegli un artista</h2><p>${escapeHtml(state.requested.name)}</p></div>
        <button type="button" class="artist-back" data-picker-close aria-label="Chiudi selezione">
          <svg viewBox="0 0 24 24"><path d="m6 6 12 12M18 6 6 18"/></svg>
        </button>
      </header>
      <div class="artist-picker-list">${artists.map(artist =>
        `<button type="button" class="artist-choice" data-picker-artist="${musicData(artist)}">
          ${artistItemArt({ artwork_url: artist.picture_url })}${artistIdentityCopy(artist)}
          <span class="artist-picker-chevron" aria-hidden="true">›</span>
        </button>`).join("")}</div>
    </div>`;
  dialog.showModal();
  const surface = dialog.firstElementChild;
  const close = async (artist) => {
    if (dialog.classList.contains("is-closing")) return;
    dialog.classList.add("is-closing");
    if (!reducedMotion.matches) {
      await surface.animate([
        { opacity: 1, transform: "none" },
        { opacity: 0, transform: "translateY(8px) scale(.98)", filter: "blur(4px)" },
      ], { duration: 155, easing: "ease-in", fill: "forwards" }).finished.catch(() => {});
    }
    if (artistState !== state || !dialog.isConnected) return;
    dialog.close();
    if (artist) openMusicArtist(artist);
    else returnFromArtist();
  };
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    void close();
  });
  dialog.addEventListener("click", event => {
    const choice = event.target.closest("[data-picker-artist]");
    if (choice) void close(readMusicAttribute(choice, "pickerArtist"));
    else if (event.target === dialog || event.target.closest("[data-picker-close]")) void close();
  });
}

function artistKey(artist) {
  return artist?.id ? `${artist.catalog}:${artist.id}` : artist?.name?.toLocaleLowerCase();
}

function stopArtistRequests() {
  artistRequest?.abort();
  artistObserver?.disconnect();
  artistPageObserver?.disconnect();
  artistEntrance.forEach(animation => animation.cancel());
  artistEntrance = [];
  artistView.querySelector(".artist-picker[open]")?.close();
  artistBackPending = false;
  artistOwnershipVisible = [];
  if (artistFrame !== undefined) cancelAnimationFrame(artistFrame);
  artistFrame = undefined;
}

function artistScrollUpdate() {
  if (screen !== "artist-page" || artistFrame !== undefined || confirmDialog.open) return;
  artistFrame = requestAnimationFrame(() => {
    artistFrame = undefined;
    if (screen !== "artist-page") return;
    const hero = artistView.querySelector(".artist-hero");
    if (!hero) return;
    const position = window.scrollY;
    artistView.classList.toggle("artist-compact", position >= hero.offsetHeight - 80);
    if (!reducedMotion.matches && position < hero.offsetHeight + 20) {
      hero.style.setProperty("--portrait-shift", `${Math.min(position * .22, 75)}px`);
    }
  });
}

function artistPhoto(profile) {
  return profile.picture_url
    ? `<img class="artist-portrait" src="/api/artwork?url=${encodeURIComponent(profile.picture_url)}" alt="" fetchpriority="high">`
    : '<div class="artist-portrait artist-portrait-fallback" aria-hidden="true"></div>';
}

function setArtistProfile(profile) {
  artistState.profile = profile;
  artistFollowButton(profile);
  const heading = artistView.querySelector(".artist-name-text");
  if (heading) heading.textContent = profile.name;
  artistView.querySelector(".artist-compact-title").textContent = artistState.collection
    ? artistSections[artistState.collection] : profile.name;
  const hero = artistView.querySelector(".artist-hero-art");
  if (hero && hero.dataset.photo !== (profile.picture_url || "")) {
    const owner = artistState;
    hero.dataset.photo = profile.picture_url || "";
    hero.innerHTML = artistPhoto(profile);
    const image = hero.querySelector("img");
    if (image) {
      whenLoaded(image, () => {
        if (owner !== artistState || !image.isConnected) return;
        if (!reducedMotion.matches && artistEntrance.every(animation => animation.playState !== "running")) {
          image.animate([{ opacity: .35 }, { opacity: 1 }], { duration: 240, easing: "ease-out" });
        }
        const palette = sampleArtwork(image);
        if (palette) {
          artistView.style.setProperty("--artist-light", palette.accent || "#ee377d");
          artistView.style.setProperty("--artist-base", palette.base || "#2a1726");
        }
      });
      image.addEventListener("error", () => {
        if (image.isConnected) image.replaceWith(Object.assign(document.createElement("div"),
          { className: "artist-portrait artist-portrait-fallback" }));
      }, { once: true });
    }
  }
}

function mountArtistPage(artist, collection, snapshot, routeScroll = 0) {
  const sameArtist = artistKey(artistState?.profile) === artistKey(artist);
  const artwork = new Map();
  if (sameArtist) {
    const shelf = [...artistView.querySelectorAll("[data-artist-section]")]
      .find(section => section.dataset.artistSection === collection);
    const images = [...(shelf?.querySelectorAll("[data-artist-src]") || []),
      ...artistView.querySelectorAll("[data-artist-src]")];
    for (const image of images) {
      if (image.complete && image.naturalWidth && !artwork.has(image.dataset.artistSrc)) {
        artwork.set(image.dataset.artistSrc, image);
      }
    }
  }
  stopArtistRequests();
  const controller = new AbortController();
  artistRequest = controller;
  const state = artistState = snapshot
    ? { ...snapshot, loading: {}, errors: {}, loaded: { ...snapshot.loaded },
        next: { ...snapshot.next }, scrolls: { ...snapshot.scrolls }, requested: artist, collection }
    : { requested: artist, profile: artist, collection, releases: [], top: [], related: [], collaborations: [],
        next: {}, loaded: {}, loading: {}, errors: {}, scrolls: {} };
  state.unresolved = false;
  state.autoPages = 0;
  state.animated = new Set();
  state.paletteSource = null;
  if (!sameArtist) {
    artistView.style.removeProperty("--artist-light");
    artistView.style.removeProperty("--artist-base");
  }
  artistView.classList.toggle("artist-collection-mode", Boolean(collection));
  artistView.classList.toggle("artist-compact", Boolean(collection));
  const parts = collection ? [collection] :
    ["featured", "latest", "top", "albums", "singles", "discography", "collaborations", "related"];
  artistView.innerHTML = `
    <div class="artist-page-bar">
      <button class="artist-back" type="button" data-artist-back aria-label="Indietro"><svg viewBox="0 0 24 24"><path d="m15 4-8 8 8 8"/></svg></button>
      <strong class="artist-compact-title"></strong>
      ${collection ? `<details class="artist-collection-options">
        <summary class="artist-back" aria-label="Opzioni raccolta">•••</summary>
        <button type="button" class="glass-pill" data-artist-sort>Inverti ordinamento</button>
      </details>` : ""}
    </div>
    ${collection ? `<header class="artist-collection-header">
      <h1 class="artist-collection-title">${escapeHtml(artistSections[collection])}</h1>
      <p data-artist-collection-subtitle></p>
      <button type="button" class="artist-collection-sort" data-artist-sort>
        <span aria-hidden="true">⇅</span> <span data-artist-sort-label></span>
      </button>
    </header>` : `
      <div class="artist-hero"><div class="artist-hero-art"></div><div class="artist-hero-light"></div>
        <div class="artist-heading">
          <h1 class="artist-name"><span class="artist-name-text"></span></h1>
          <button type="button" class="artist-follow" data-follow-artist aria-pressed="false" aria-label="Segui +" hidden>
            <span class="artist-follow-icon" aria-hidden="true">+</span><span>Segui</span>
          </button>
        </div>
      </div>`}
    <div class="artist-message" aria-live="polite"></div>
    <dialog class="artist-picker" aria-labelledby="artistPickerTitle"></dialog>
    <div class="artist-sections">
      ${parts.map(part => `<section class="artist-section" data-artist-section="${part}"></section>`).join("")}
    </div>`;
  setArtistProfile(state.profile);
  renderArtistSections(null, artwork);
  window.scrollTo(0, routeScroll || 0);
  artistScrollUpdate();
  if (!artistExit && !collection && !reducedMotion.matches) artistEntrance = artistTransition();
  void prepareArtistPage(state, controller, routeScroll);
}

async function prepareArtistPage(state, controller, routeScroll) {
  const signal = controller.signal;
  const valid = () => !signal.aborted && artistState === state;
  const message = artistView.querySelector(".artist-message");
  try {
    let profile = state.profile;
    if (profile.catalog !== "deezer" || !profile.id) {
      const { artists } = await request(`/api/artists/resolve?name=${encodeURIComponent(profile.name)}`, { signal });
      if (!valid()) return;
      if (artists.length !== 1 || (profile.id && profile.catalog !== "deezer")) {
        state.unresolved = true;
        renderArtistSections();
        if (artists.length) showArtistPicker(artists);
        else message.innerHTML = `<p>Artista non trovato nel catalogo.</p><button class="text-button" type="button" data-music-search="${escapeHtml(profile.name)}">Cerca nel catalogo</button>`;
        return;
      }
      profile = artists[0];
      state.requested = profile;
      if (activeMusicRoute?.screen === "artist-page" && !activeMusicRoute.panel) {
        activeMusicRoute = { ...activeMusicRoute, artist: profile };
        history.replaceState({ proxi: activeMusicRoute }, "");
      }
      setArtistProfile(profile);
    }
    const root = `/api/artists/deezer/${encodeURIComponent(profile.id)}`;
    state.root = root;
    if (!state.collection) void loadArtistLogo(profile.id, signal);
    // The profile and initial shelves load independently. The server coalesces
    // profile requests from the releases endpoint.
    if (!state.loaded.profile) {
      request(root, { signal }).then(data => {
        if (valid()) {
          state.loaded.profile = true;
          setArtistProfile(data);
        }
      }).catch(() => { /* Keep the portrait and name already supplied by navigation. */ });
    }
    const first = ["related", "top", "collaborations"].includes(state.collection)
      ? state.collection : "releases";
    const pending = [loadArtistPart(first, 0)];
    if (!state.collection) {
      pending.push(loadArtistPart("top", 0));
      const lazy = ["collaborations", "related"].filter(part => !state.loaded[part]);
      if (lazy.length) {
        artistObserver = new IntersectionObserver(entries => {
          for (const entry of entries) {
            if (!valid() || !entry.isIntersecting) continue;
            artistObserver.unobserve(entry.target);
            void loadArtistPart(entry.target.dataset.artistSection, 0);
          }
        }, { rootMargin: "250px" });
        for (const part of lazy) {
          const section = artistView.querySelector(`[data-artist-section="${part}"]`);
          if (section) artistObserver.observe(section);
        }
      }
    }
    if (routeScroll) {
      await Promise.all(pending);
      if (valid()) {
        if (confirmDialog.open && activeMusicRoute?.panel) {
          lockedScrollY = routeScroll;
        } else {
          window.scrollTo(0, routeScroll);
        }
      }
      artistScrollUpdate();
    }
  } catch (error) {
    if (!valid()) return;
    state.unresolved = true;
    message.innerHTML = `<p>${escapeHtml(error.message)}</p><button class="text-button" type="button" data-artist-retry="profile">Riprova</button>`;
    renderArtistSections();
  }
}

async function loadArtistLogo(native, signal) {
  const heading = artistView.querySelector(".artist-name");
  if (!heading || !/^\d{1,20}$/.test(native)) return;
  const endpoint = `/api/artists/deezer/${native}/logo`;
  try {
    const { url } = await request(endpoint, { signal });
    if (url !== endpoint + "/image" || signal.aborted || !heading.isConnected) return;
    const image = new Image();
    image.alt = "";
    image.className = "artist-logo";
    image.src = url;
    await image.decode();
    if (signal.aborted || !heading.isConnected) return;
    heading.classList.add("has-logo");
    heading.append(image);
  } catch {
    // The accessible name is already in place while the optional logo loads.
  }
}

async function loadArtistPart(part, page) {
  const state = artistState;
  const signal = artistRequest?.signal;
  if (!state?.root || signal?.aborted || state.loading[part] || page == null ||
      (state.loaded[part] && page === 0 && !state.errors[part])) return;
  state.loading[part] = true;
  delete state.errors[part];
  renderArtistSections(part);
  try {
    const payload = await request(`${state.root}/${part}?page=${page}`, { signal });
    if (signal?.aborted || artistState !== state) return;
    const combined = page ? [...state[part], ...payload.items] : payload.items;
    state[part] = [...new Map(combined.map(item => [
      part === "related" ? artistKey(item) : musicPanelKey(item), item,
    ])).values()];
    state.loaded[part] = true;
    state.next[part] = payload.next_page;
  } catch (error) {
    if (signal?.aborted || artistState !== state) return;
    state.errors[part] = error.message;
  } finally {
    if (!signal?.aborted && artistState === state) {
      state.loading[part] = false;
      renderArtistSections(part);
      syncPlayButtonsUI();
      void refreshVisibleOwnership();
    }
  }
}

function artistItemArt(item, deferSource = false) {
  return item.artwork_url
    ? `<img loading="lazy" decoding="async" ${deferSource ? "data-artist-src" : "src"}="/api/artwork?url=${encodeURIComponent(item.artwork_url)}" alt="">`
    : '<span class="artist-art-placeholder" aria-hidden="true">♫</span>';
}

function artistDate(item, full = false) {
  if (!item.release_date) return "";
  return full ? new Intl.DateTimeFormat("it", { timeZone: "UTC", day: "numeric", month: "short", year: "numeric" })
    .format(new Date(item.release_date)) : item.release_date.slice(0, 4);
}

function artistType(item) {
  return ({ album: "Album", single: "Singolo", ep: "EP" })[item.release_type] || "";
}

function artistPlay(item) {
  if (item.kind !== "track") return "";
  return `<button class="artist-play" type="button" data-artist-play="${musicData(musicDescriptor(item))}" data-preview-key="artist:${escapeHtml(musicPanelKey(item))}" aria-label="Anteprima ${escapeHtml(item.title)}">${PLAY_ICON_SVG}</button>`;
}

function artistItem(item, index, mode, deferSource = false) {
  const art = artistItemArt(item, deferSource);
  const meta = mode === "top" || mode === "collaborations"
    ? musicArtistsMarkup(item) || escapeHtml(item.artist)
    : escapeHtml([mode === "albums" ? "" : artistType(item), artistDate(item, mode === "featured")].filter(Boolean).join(" · "));
  const label = mode === "featured" ? "Apri " + item.title : item.title;
  return `<article class="artist-item" data-artist-item="${escapeHtml(musicPanelKey(item))}">
    ${mode === "top" ? `<span class="artist-rank">${index + 1}</span>` : ""}
    <button class="artist-item-art" type="button" data-music-panel="${musicData(musicDescriptor(item))}" aria-label="${escapeHtml(label)}">${art}</button>
    <div class="artist-item-copy">${musicPanelLink(item, item.title)}<span class="artist-item-meta">${meta}</span></div>
    <span data-artist-ownership>${ownershipMark(item)}</span>
    ${artistPlay(item)}
  </article>`;
}

function renderArtistSections(changed, artwork) {
  const state = artistState;
  const recent = state.releases.filter(item => item.release_date).sort((a, b) => b.release_date.localeCompare(a.release_date));
  const rows = { featured: recent.slice(0, 1), latest: recent,
    albums: state.releases.filter(item => item.release_type === "album"),
    singles: state.releases.filter(item => ["single", "ep"].includes(item.release_type)),
    discography: state.releases, top: state.top, collaborations: state.collaborations, related: state.related };
  if (!state.profile.picture_url && recent[0]?.artwork_url) {
    setArtistProfile({ ...state.profile, picture_url: recent[0].artwork_url });
  }
  const data = new Map([...state.releases, ...state.top, ...state.collaborations].map(item => [musicPanelKey(item), item]));
  for (const section of artistView.querySelectorAll("[data-artist-section]")) {
    const key = section.dataset.artistSection;
    const part = ["related", "top", "collaborations"].includes(key) ? key : "releases";
    if (changed && part !== changed) continue;
    const primary = ["featured", "top", "related", "collaborations"].includes(key) || state.collection;
    const values = rows[key];
    if (state.collection) {
      const noun = ({ albums: ["album", "album"], singles: ["singolo o EP", "singoli ed EP"],
        discography: ["uscita", "uscite"], related: ["artista", "artisti"] })[key] || ["brano", "brani"];
      artistView.querySelector("[data-artist-collection-subtitle]").textContent =
        `${state.profile.name} · ${values.length} ${noun[values.length === 1 ? 0 : 1]}`;
      artistView.querySelector("[data-artist-sort-label]").textContent =
        state.oldestFirst ? "Dal più vecchio" : "Dal più recente";
      const canSort = values.some(item => item.release_date);
      artistView.querySelector(".artist-collection-sort").hidden = !canSort;
      artistView.querySelector(".artist-collection-options").hidden = !canSort;
    }
    // Unknown release types remain accessible in the complete discography.
    if (key === "discography" && !state.collection &&
        values.every(item => ["album", "single", "ep"].includes(item.release_type))) {
      section.hidden = true;
      section.replaceChildren();
      continue;
    }
    if ((!values.length && (!primary || (state.loaded[part] && !state.errors[part]))
        && !(state.collection && state.next[part] != null)) || state.unresolved) {
      section.hidden = true;
      section.replaceChildren();
      continue;
    }
    section.hidden = false;
    const limit = key === "top" ? 8 : key === "featured" ? 1 : 6;
    const displayed = state.collection ? [...values].sort((a, b) => {
      const left = a.release_date || "";
      const right = b.release_date || "";
      if (!left || !right) return Number(!left) - Number(!right);
      return state.oldestFirst ? left.localeCompare(right) : right.localeCompare(left);
    }) : values.slice(0, limit);
    const hasMore = key !== "featured" && (values.length > limit || state.next[part] != null);
    const previous = section.querySelector("[data-artist-rail]")?.scrollLeft ?? state.scrolls[key] ?? 0;
    const rowClass = ["top", "featured", "collaborations"].includes(key) ? "artist-list" :
      key === "related" ? "artist-related" : "artist-shelf";
    const controls = state.collection && state.next[part] != null && !state.loading[part] && !state.errors[part]
      ? `<button class="text-button artist-more" type="button" data-artist-next="${part}">Carica altri</button>` : "";
    const existing = new Map([...section.querySelectorAll(".artist-item, .artist-related-person")]
      .map(node => [node.dataset.artistItem || node.dataset.musicArtist, node]));
    const next = document.createElement("template");
    next.innerHTML = `
      ${state.collection ? "" : `<div class="artist-section-head"><h2>${key === "featured" ? "Ultima uscita" : artistSections[key]}</h2>
        ${hasMore ? `<button type="button" data-artist-collection="${key}">Vedi tutto <span aria-hidden="true">›</span></button>` : ""}</div>`}
      <div class="${rowClass}" data-artist-rail="${key}">
        ${displayed.map((item, index) => key === "related"
          ? `<button class="artist-related-person" type="button" data-music-artist="${musicData(item)}">${artistItemArt({ artwork_url: item.picture_url }, true)}<span>${escapeHtml(item.name)}</span></button>`
          : artistItem(item, index, key, true)).join("")}
        ${!values.length && !state.errors[part] && !state.loaded[part] ? '<div class="artist-skeleton shimmer" aria-label="Caricamento"></div>' : ""}
      </div>
      ${state.errors[part] && primary ? `<div class="artist-inline-status">${escapeHtml(state.errors[part])}
        <button class="text-button" type="button" data-artist-retry="${part}">Riprova</button></div>` : ""}
      ${controls}`;
    let entering = 0;
    for (const node of next.content.querySelectorAll(".artist-item, .artist-related-person")) {
      const previousNode = existing.get(node.dataset.artistItem || node.dataset.musicArtist);
      const image = node.querySelector("[data-artist-src]");
      if (previousNode && previousNode.querySelector("[data-artist-src]")?.dataset.artistSrc === image?.dataset.artistSrc) {
        for (const selector of [".artist-item-meta", ".artist-rank", "[data-artist-ownership]"]) {
          const slot = previousNode.querySelector(selector);
          const markup = node.querySelector(selector)?.innerHTML;
          if (slot && markup != null && slot.innerHTML !== markup) slot.innerHTML = markup;
        }
        node.replaceWith(previousNode);
        continue;
      }
      if (image) {
        const source = image.dataset.artistSrc;
        const loaded = artwork?.get(source);
        if (loaded) {
          artwork.delete(source);
          image.replaceWith(loaded);
        } else {
          image.src = source;
        }
      }
      if (state.collection && !reducedMotion.matches) {
        node.classList.add("artist-collection-enter");
        node.style.setProperty("--artist-enter-delay", `${Math.min(entering++, 9) * 32}ms`);
        node.addEventListener("animationend", () => node.classList.remove("artist-collection-enter"), { once: true });
      }
    }
    section.replaceChildren(next.content);
    section.querySelector("[data-artist-rail]").scrollLeft = previous;
    if (displayed.length && !state.collection && !state.animated?.has(key)) {
      (state.animated ??= new Set()).add(key);
      revealVisible(section, ".artist-item, .artist-related-person");
    }
  }
  if (state.collection && !state.paletteSource && !artistView.style.getPropertyValue("--artist-light")) {
    const image = artistView.querySelector("[data-artist-src]");
    if (image) {
      state.paletteSource = image;
      whenLoaded(image, () => {
        if (artistState !== state || !image.isConnected) return;
        const palette = sampleArtwork(image);
        if (!palette) return;
        artistView.style.setProperty("--artist-light", palette.accent || "#ee377d");
        artistView.style.setProperty("--artist-base", palette.base || "#2a1726");
      });
    }
  }
  artistPageObserver?.disconnect();
  const more = artistView.querySelector("[data-artist-next]");
  if (more && state.autoPages < 2) {
    artistPageObserver = new IntersectionObserver(entries => {
      if (artistState !== state || !entries.some(entry => entry.isIntersecting)) return;
      artistPageObserver.disconnect();
      state.autoPages++;
      void loadArtistPart(more.dataset.artistNext, state.next[more.dataset.artistNext]);
    }, { rootMargin: "140px" });
    artistPageObserver.observe(more);
  }
  const ownershipSlots = new Map();
  for (const node of artistView.querySelectorAll("[data-artist-item]")) {
    const key = node.dataset.artistItem;
    if (!ownershipSlots.has(key)) ownershipSlots.set(key, []);
    ownershipSlots.get(key).push(node.querySelector("[data-artist-ownership]"));
  }
  artistOwnershipVisible = [...ownershipSlots].map(([key, slots]) => ({
    item: data.get(key),
    apply: item => {
      for (const slot of slots) if (slot.isConnected) slot.innerHTML = ownershipMark(item);
    },
  })).filter(target => target.item);
}

