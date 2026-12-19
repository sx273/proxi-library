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
  workerRegistration ??= navigator.serviceWorker.register("/service-worker.js", { updateViaCache: "none" }).catch(error => {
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

function prepareDeviceProfile() {
  if (deviceProfile.introduced) return;
  const intro = document.querySelector("#profileIntro");
  const title = document.querySelector("#profileIntroTitle");
  const input = document.querySelector("#profileIntroName");
  const form = document.querySelector("#profileIntroForm");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const viewport = window.visualViewport;
  const fit = () => {
    if (!viewport) return;
    intro.style.setProperty("--profile-height", viewport.height + "px");
    intro.style.setProperty("--profile-top", viewport.offsetTop + "px");
  };
  fit();
  viewport?.addEventListener("resize", fit);
  viewport?.addEventListener("scroll", fit);
  document.body.classList.add("introducing");
  intro.hidden = false;

  function finish(name) {
    if (intro.classList.contains("profile-leaving")) return;
    saveDeviceName(name);
    input.blur();
    const close = () => {
      viewport?.removeEventListener("resize", fit);
      viewport?.removeEventListener("scroll", fit);
      intro.hidden = true;
      document.body.classList.remove("introducing", "revealing-store");
    };
    if (reduced.matches) return close();
    intro.classList.add("profile-leaving");
    document.body.classList.add("revealing-store");
    setTimeout(close, 820);
  }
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

  return () => {
    const phrase = title.getAttribute("aria-label");
    if (reduced.matches) {
      title.textContent = phrase;
      form.hidden = false;
      return;
    }
    let delay = 0;
    for (const char of phrase) {
      if (char === " ") {
        title.append(" ");
        delay += 310;
        continue;
      }
      const letter = document.createElement("span");
      letter.textContent = char;
      letter.setAttribute("aria-hidden", "true");
      letter.className = "splash-char";
      letter.style.animationDelay = delay + "ms";
      title.append(letter);
      delay += 65;
    }
    const show = () => { form.hidden = false; };
    title.lastElementChild.addEventListener("animationend", show, { once: true });
    // Preserve access if styles are unavailable or the OS cancels motion.
    setTimeout(show, delay + 500);
  };
}
