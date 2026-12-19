let notificationRegistration;
let notificationConfig;
let currentPushSubscription;
let notificationsPreparing;

function notificationElements() {
  return {
    message: document.querySelector("#pushStatus"),
    enable: document.querySelector("#pushEnable"),
    test: document.querySelector("#pushTest"),
    disable: document.querySelector("#pushDisable"),
    downloads: document.querySelector("#pushDownloads"),
    artists: document.querySelector("#pushArtists"),
  };
}

function pushKey(value) {
  const unpadded = value.replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(unpadded.padEnd(Math.ceil(unpadded.length / 4) * 4, "=")), c => c.charCodeAt(0));
}

async function prepareNotifications() {
  const ui = notificationElements();
  if (!window.isSecureContext || !("Notification" in window) || !("PushManager" in window) ||
      !("serviceWorker" in navigator)) {
    ui.message.textContent = "Le notifiche richiedono l’indirizzo HTTPS Tailscale e un browser compatibile. Su Android usa Chrome. Su iPhone e iPad apri la web app dalla schermata Home.";
    return;
  }
  if (notificationsPreparing) return notificationsPreparing;
  notificationsPreparing = (async () => {
    try {
      notificationConfig = await request("/api/notifications/config");
      if (!notificationConfig.public_key || notificationConfig.origin !== location.origin) {
        ui.message.textContent = "Web Push non è attivo su questa origine.";
        return;
      }
      await registerProxiWorker();
      notificationRegistration = await navigator.serviceWorker.ready;
      const subscription = currentPushSubscription = await notificationRegistration.pushManager.getSubscription();
      const existing = subscription?.options?.applicationServerKey;
      const expected = pushKey(notificationConfig.public_key);
      const changed = existing && (existing.byteLength !== expected.length ||
        new Uint8Array(existing).some((value, i) => value !== expected[i]));
      ui.test.hidden = true;
      if (subscription && !changed) {
        const { preferences } = await request("/api/notifications/preferences", {
          method: "POST", body: JSON.stringify({ endpoint: subscription.endpoint }),
        });
        if (preferences) {
          ui.test.hidden = false;
          ui.downloads.checked = preferences.downloads;
          ui.artists.checked = preferences.artists;
        }
      }
      ui.enable.disabled = Boolean(changed) || Notification.permission === "denied";
      ui.disable.hidden = !subscription;
      ui.enable.textContent = subscription ? "Salva notifiche" : "Attiva notifiche";
      ui.message.textContent = changed ? "Chiave del server cambiata. Disattiva e riattiva le notifiche."
        : Notification.permission === "denied"
        ? "Consenti le notifiche nelle impostazioni del dispositivo."
        : subscription && ui.test.hidden ? "Salva di nuovo le notifiche per registrare il dispositivo."
        : subscription ? "Sottoscrizione presente su questo dispositivo." : "";
    } catch {
      ui.message.textContent = "Configurazione delle notifiche non disponibile.";
    } finally {
      notificationsPreparing = undefined;
    }
  })();
  return notificationsPreparing;
}

function bindNotifications() {
  const ui = notificationElements();
  ui.enable.addEventListener("click", async () => {
    if (!notificationRegistration) return;
    ui.enable.disabled = true;
    try {
      // Calling subscribe before the first await preserves the activating gesture on WebKit.
      const manager = notificationRegistration.pushManager;
      const subscription = currentPushSubscription || await manager.subscribe({
        userVisibleOnly: true, applicationServerKey: pushKey(notificationConfig.public_key),
      });
      currentPushSubscription = subscription;
      const { endpoint, keys } = subscription.toJSON();
      await request("/api/notifications/subscription", {
        method: "PUT", body: JSON.stringify({ endpoint, keys, downloads: ui.downloads.checked, artists: ui.artists.checked }),
      });
      ui.message.textContent = "Preferenze salvate.";
      ui.enable.textContent = "Salva notifiche";
      ui.disable.hidden = ui.test.hidden = false;
    } catch {
      ui.message.textContent = "Impossibile attivare le notifiche.";
    } finally {
      ui.enable.disabled = Notification.permission === "denied";
    }
  });
  ui.test.addEventListener("click", async () => {
    ui.test.disabled = true;
    try {
      await request("/api/notifications/test", {
        method: "POST", body: JSON.stringify({ endpoint: currentPushSubscription.endpoint }),
      });
      ui.message.textContent = "Prova in coda per questo dispositivo. Attendi la notifica.";
    } catch (error) {
      ui.message.textContent = error.message || "Impossibile inviare la prova.";
    } finally {
      ui.test.disabled = false;
    }
  });
  ui.disable.addEventListener("click", async () => {
    ui.disable.disabled = true;
    try {
      const subscription = await notificationRegistration?.pushManager.getSubscription();
      if (subscription) {
        await request("/api/notifications/subscription", {
          method: "DELETE", body: JSON.stringify({ endpoint: subscription.endpoint }),
        });
        await subscription.unsubscribe();
      }
      currentPushSubscription = undefined;
      ui.disable.hidden = ui.test.hidden = true;
      ui.enable.disabled = Notification.permission === "denied";
      ui.enable.textContent = "Attiva notifiche";
      ui.message.textContent = "Notifiche disattivate.";
    } catch {
      ui.message.textContent = "Impossibile disattivare le notifiche.";
    } finally {
      ui.disable.disabled = false;
    }
  });
}
