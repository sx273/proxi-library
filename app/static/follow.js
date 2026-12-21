let followFeedRequest;
let followFeedChecked = 0;
let openedReleaseLink;

function artistFollowButton(profile) {
  const button = artistView.querySelector("[data-follow-artist]");
  if (!button || profile?.catalog !== "deezer" || !/^\d+$/.test(profile.id)) return;
  if (button.dataset.artistId === profile.id) return;
  button.dataset.artistId = profile.id;
  button.hidden = false;
  button.disabled = true;
  request(`/api/follow/artists/${profile.id}`).then(result => {
    if (button.isConnected) paintArtistFollow(button, result.following);
  }).catch(() => {
    if (button.isConnected) {
      button.disabled = false;
      button.dataset.loadFailed = "true";
    }
  });
}

function paintArtistFollow(button, following) {
  button.setAttribute("aria-pressed", String(following));
  button.setAttribute("aria-label", following ? "Segui ✓" : "Segui +");
  button.querySelector(".artist-follow-icon").textContent = following ? "✓" : "+";
  delete button.dataset.loadFailed;
  button.disabled = false;
}

async function changeArtistFollow(button) {
  if (!button.dataset.artistId) return;
  button.disabled = true;
  const path = `/api/follow/artists/${button.dataset.artistId}`;
  try {
    const method = button.dataset.loadFailed ? "GET" : button.getAttribute("aria-pressed") === "true" ? "DELETE" : "PUT";
    const result = await request(path, { method });
    paintArtistFollow(button, result.following);
    if (method !== "GET") void loadFollowedReleases(true);
  } catch (error) {
    showToast(error.message);
    button.disabled = false;
  }
}

function loadFollowedReleases(force = false) {
  if (followFeedRequest && !force) return followFeedRequest;
  if (!force && Date.now() - followFeedChecked < 60000) return;
  const section = document.querySelector("#followedReleases");
  const pending = request("/api/follow/releases").then(({ items }) => {
    if (followFeedRequest !== pending) return;
    section.querySelector(".follow-release-list").innerHTML = items.map((item, index) => artistItem(item, index, "featured")).join("");
    section.hidden = !items.length;
    followFeedChecked = Date.now();
  }).catch(() => {}).finally(() => {
    if (followFeedRequest === pending) followFeedRequest = undefined;
  });
  followFeedRequest = pending;
  return pending;
}

async function openFollowedReleaseLink(query) {
  const params = new URLSearchParams(query);
  const artist = params.get("artist");
  const album = params.get("album");
  const key = `${artist}/${album}`;
  if (!/^\d{1,20}$/.test(artist || "") || !/^\d{1,20}$/.test(album || "") || openedReleaseLink === key) return;
  openedReleaseLink = key;
  navigate("home");
  try {
    const item = await request(`/api/follow/releases/${key}`);
    if (location.hash.startsWith("#release?")) await openStoreAlbumModal(item);
  } catch (error) {
    openedReleaseLink = undefined;
    showToast(error.message);
  }
}
