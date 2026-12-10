"use strict";
const $ = (id) => document.getElementById(id);

(async () => {
  const s = await getSettings();
  $("serverUrl").value = s.serverUrl;
  $("token").value = s.token;
})();

async function save() {
  await ext.storage.local.set({ serverUrl: $("serverUrl").value.trim() || DEFAULTS.serverUrl, token: $("token").value.trim() });
}

$("save").addEventListener("click", async () => { await save(); $("msg").textContent = "Saved."; });
$("test").addEventListener("click", async () => {
  await save();
  try {
    await api("/api/health");
    $("msg").textContent = "Connected.";
    $("msg").className = "muted";
  } catch (e) {
    $("msg").textContent = e.message;
    $("msg").className = "error";
  }
});
