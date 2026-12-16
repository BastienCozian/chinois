// Lance Edge (ou Chrome) sans fenêtre, ouvre mesure.html et mesure les fichiers donnés.
// node piloter.js <navigateur.exe> <liste.json : chemins absolus> <sortie.json>
// Pas de dépendance : Node 22+ (fetch et WebSocket intégrés), protocole de débogage du navigateur.
"use strict";
const { spawn } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { pathToFileURL } = require("url");

const [navigateur, liste, sortie] = process.argv.slice(2);
const PORT = 9300 + Math.floor(Math.random() * 600);
const profil = fs.mkdtempSync(path.join(os.tmpdir(), "mesure-volume-"));
const nav = spawn(navigateur, ["--headless", "--disable-gpu", "--allow-file-access-from-files",
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${profil}`, "about:blank"], { stdio: "ignore" });
const attendre = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  let cibles = null;
  for (let i = 0; i < 60 && !cibles; i++) {
    try { cibles = await (await fetch(`http://127.0.0.1:${PORT}/json`)).json(); } catch { await attendre(500); }
  }
  if (!cibles) throw new Error("le navigateur ne répond pas");
  const ws = new WebSocket(cibles.find((c) => c.type === "page").webSocketDebuggerUrl);
  let n = 0;
  const attente = {};
  const envoyer = (method, params) => new Promise((ok) => { const id = ++n; attente[id] = ok; ws.send(JSON.stringify({ id, method, params })); });
  ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && attente[m.id]) attente[m.id](m); };
  await new Promise((r) => (ws.onopen = r));
  await envoyer("Page.enable");
  await envoyer("Page.navigate", { url: pathToFileURL(path.join(__dirname, "mesure.html")).href });
  await attendre(1500);
  const urls = JSON.parse(fs.readFileSync(liste, "utf8")).map((f) => pathToFileURL(f).href);
  const r = await envoyer("Runtime.evaluate", { expression: `mesurerTout(${JSON.stringify(urls)})`, awaitPromise: true, returnByValue: true });
  if (!r.result || !r.result.result || r.result.result.type !== "string") throw new Error("mesure impossible : " + JSON.stringify(r).slice(0, 300));
  const brut = JSON.parse(r.result.result.value), res = {};
  JSON.parse(fs.readFileSync(liste, "utf8")).forEach((f, i) => { res[f] = brut[urls[i]]; });
  fs.writeFileSync(sortie, JSON.stringify(res), "utf8");
  ws.close();
})().catch((e) => { console.error(e.message); process.exitCode = 1; }).finally(() => {
  nav.kill();
  setTimeout(() => { try { fs.rmSync(profil, { recursive: true, force: true }); } catch { /* profil encore verrouillé */ } process.exit(); }, 1000);
});
