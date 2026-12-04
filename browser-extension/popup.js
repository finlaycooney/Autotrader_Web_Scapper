/* global SITES */
const $ = (id) => document.getElementById(id);

function ago(iso) {
  const s = Math.round((Date.now() - new Date(iso)) / 1000);
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  return new Date(iso).toLocaleTimeString();
}

async function render() {
  $("sites").textContent = SITES.map((s) => s.name).join(", ");
  const local = await chrome.storage.local.get(["paused", "endpoint", "queue"]);
  const session = await chrome.storage.session.get(["stats", "last"]);
  $("paused").checked = Boolean(local.paused);
  $("endpoint").value = local.endpoint || "";

  const st = await chrome.runtime.sendMessage({ type: "status" });
  const conn = $("conn");
  if (st.connected) {
    conn.textContent = `Connected to the tracker (${st.endpoint}).`;
    conn.className = "status ok";
  } else {
    conn.innerHTML = "Tracker not running. Pages are saved until it is. In <code>~/autotrader-scrapper</code> run " +
      "<code>scripts/macos/capture-agent.sh install</code> (starts it at login) or <code>python -m tracker capture</code>.";
    conn.className = "status bad";
  }

  const s = session.stats;
  if (s) {
    $("stats").textContent = `${s.pages} page(s) read: ${s.cars} car sighting(s), ${s.new} new, ${s.price_changes} price change(s).`;
  }
  const last = session.last;
  if (last) {
    $("last").textContent = `Last: ${last.kind} page, ${ago(last.at)}. ${last.message || ""}`;
  }

  const queue = Array.isArray(local.queue) ? local.queue : [];
  $("queue-box").hidden = queue.length === 0;
  $("queue").textContent = `${queue.length} page(s) saved while the tracker wasn't running.`;
}

$("paused").addEventListener("change", async (e) => {
  await chrome.storage.local.set({ paused: e.target.checked });
});

$("save").addEventListener("click", async () => {
  await chrome.storage.local.set({ endpoint: $("endpoint").value.trim() });
  render();
});

$("flush").addEventListener("click", async () => {
  const r = await chrome.runtime.sendMessage({ type: "flush" });
  $("queue").textContent = r.sent ? `Sent ${r.sent}.` : "Couldn't reach the tracker.";
  setTimeout(render, 800);
});

$("export").addEventListener("click", async () => {
  const { queue } = await chrome.storage.local.get("queue");
  const data = { version: 1, exported_at: new Date().toISOString(), captures: queue || [] };
  const blob = new Blob([JSON.stringify(data)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `car-captures-${new Date().toISOString().slice(0, 10)}.json`;
  a.click();
  $("queue").textContent = "Exported. Import it with: python -m tracker import <file>. Then press Clear.";
});

$("clear").addEventListener("click", async () => {
  if (!confirm("Delete the waiting pages? Export them first if you haven't.")) return;
  await chrome.storage.local.set({ queue: [] });
  render();
});

render();
