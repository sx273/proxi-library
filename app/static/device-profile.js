const profileKey = "proxi-device-profile";
const deviceProfile = (() => {
  try {
    const saved = JSON.parse(localStorage.getItem(profileKey));
    if (typeof saved?.name === "string" && saved.name.length <= 64 &&
        /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(saved.deviceId)) return saved;
  } catch { /* Storage can be disabled or cleared. */ }
  // getRandomValues is also available on the local HTTP origin.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  const profile = { deviceId: hex.replace(/^(........)(....)(....)(....)/, "$1-$2-$3-$4-"), name: "", introduced: false };
  try { localStorage.setItem(profileKey, JSON.stringify(profile)); } catch {}
  return profile;
})();

function saveDeviceName(value) {
  const name = value.trim();
  if (name.length > 64 || /[\x00-\x1f\x7f]/.test(name)) return false;
  Object.assign(deviceProfile, { name, introduced: true });
  try {
    localStorage.setItem(profileKey, JSON.stringify(deviceProfile));
    return true;
  } catch { return false; }
}

let workerRegistration;
function registerProxiWorker() {
  if (!isSecureContext || !("serviceWorker" in navigator)) return Promise.resolve(null);
  workerRegistration ??= navigator.serviceWorker.register("/service-worker.js").catch(error => {
    workerRegistration = undefined;
    throw error;
  });
  return workerRegistration;
}

let installPrompt;
let installedThisVisit = false;
const standaloneMode = matchMedia("(display-mode: standalone)");
function updateInstallButton() {
  const button = document.querySelector("#installApp");
  button.hidden = !installPrompt || installedThisVisit || standaloneMode.matches || navigator.standalone === true;
}

window.addEventListener("beforeinstallprompt", event => {
  event.preventDefault();
  installPrompt = event;
  updateInstallButton();
});
window.addEventListener("appinstalled", () => {
  installedThisVisit = true;
  installPrompt = undefined;
  updateInstallButton();
});
standaloneMode.addEventListener?.("change", updateInstallButton);

function bindDeviceProfile() {
  document.querySelector("#profileSaveName").addEventListener("click", () => {
    const input = document.querySelector("#profileSettingsName");
    const status = document.querySelector("#profileSettingsStatus");
    status.textContent = saveDeviceName(input.value) ? "Nome salvato su questo browser." :
      "Impossibile salvare il nome su questo browser.";
  });
  document.querySelector("#profileSettingsName").addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      document.querySelector("#profileSaveName").click();
    }
  });
  document.querySelector("#installApp").addEventListener("click", async event => {
    if (event.currentTarget.hidden) return;
    const prompt = installPrompt;
    installPrompt = undefined;
    updateInstallButton();
    try { await prompt.prompt(); }
    catch { document.querySelector("#profileSettingsStatus").textContent = "Installazione non disponibile. Riprova dal menu del browser."; }
  });
  void registerProxiWorker().catch(() => {});
}

function openDeviceProfile() {
  if (deviceProfile.introduced) return;
  const openDialog = document.querySelector("dialog[open]");
  if (openDialog) {
    openDialog.addEventListener("close", openDeviceProfile, { once: true });
    return;
  }
  const dialog = document.querySelector("#profileIntro");
  const input = document.querySelector("#profileIntroName");
  const viewport = window.visualViewport;
  const fitViewport = () => {
    dialog.style.setProperty("--profile-height", `${viewport.height}px`);
    dialog.style.setProperty("--profile-top", `${viewport.offsetTop}px`);
  };
  if (viewport) {
    fitViewport();
    viewport.addEventListener("resize", fitViewport);
    viewport.addEventListener("scroll", fitViewport);
  }
  dialog.addEventListener("close", () => {
    viewport?.removeEventListener("resize", fitViewport);
    viewport?.removeEventListener("scroll", fitViewport);
  }, { once: true });
  const form = document.querySelector("#profileIntroForm");
  const finish = name => {
    if (dialog.classList.contains("profile-leaving")) return;
    saveDeviceName(name);
    input.blur();
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) dialog.close();
    else {
      dialog.classList.add("profile-leaving");
      setTimeout(() => dialog.close(), 280);
    }
  };
  input.addEventListener("input", () => input.setCustomValidity(""));
  form.addEventListener("submit", event => {
    event.preventDefault();
    const name = input.value.trim();
    if (name) finish(name);
    else {
      input.setCustomValidity("Inserisci un nome o scegli Salta.");
      input.reportValidity();
    }
  });
  document.querySelector("#profileSkip").addEventListener("click", () => finish(""));
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    finish("");
  });
  dialog.showModal();
}
