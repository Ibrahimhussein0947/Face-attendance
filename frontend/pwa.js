"use strict";
// Installing the site as an app.
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

(() => {
  const button = document.getElementById("install");
  const installed = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  const ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
  let prompt = null;
  if (!installed) button.hidden = false;

  addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); prompt = e; button.hidden = false; });
  addEventListener("appinstalled", () => { prompt = null; button.hidden = true; });

  const help = document.getElementById("install-help");
  button.addEventListener("click", async () => {
    if (prompt) {                         // Android, Windows, ChromeOS: the browser's own install window
      prompt.prompt();
      await prompt.userChoice;
      prompt = null;
      return;
    }
    help.querySelector("p").textContent = ios
      ? "On iPhone or iPad: open this page in Safari, tap the Share button, then Add to Home Screen."
      : "Open your browser menu and choose Install app or Add to Home screen. If it is already installed, open it from your apps.";
    help.hidden = false;
  });
  help.querySelector("button").addEventListener("click", () => { help.hidden = true; });
})();
