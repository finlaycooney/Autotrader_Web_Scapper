// Sends captures to the tracker on this computer (python -m tracker capture). If it isn't running,
// captures wait in a queue that is sent later or exported to a file for `python -m tracker import`.
//
// The only network requests this extension makes are to that local tracker address.

const DEFAULT_ENDPOINT = "http://127.0.0.1:8765";
const QUEUE_LIMIT = 300;

async function settings() {
  const { endpoint, paused } = await chrome.storage.local.get(["endpoint", "paused"]);
  return { endpoint: localOnly(endpoint) || DEFAULT_ENDPOINT, paused: Boolean(paused) };
}

// Refuse anything that isn't this computer, whatever ends up in settings.
function localOnly(endpoint) {
  if (!endpoint) return null;
  try {
    const u = new URL(endpoint);
    if (u.protocol === "http:" && ["127.0.0.1", "localhost"].includes(u.hostname)) return u.origin;
  } catch (e) {
    /* fall through */
  }
  return null;
}

async function post(endpoint, captures) {
  const res = await fetch(`${endpoint}/capture`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ captures }),
  });
  if (!res.ok) throw new Error(`Tracker answered ${res.status}`);
  return res.json();
}

async function getQueue() {
  const { queue } = await chrome.storage.local.get("queue");
  return Array.isArray(queue) ? queue : [];
}

async function enqueue(capture) {
  let queue = await getQueue();
  // A results page grows as you scroll; the latest copy has every car, so keep only that one.
  queue = queue.filter((c) => c.url !== capture.url);
  queue.push(capture);
  if (queue.length > QUEUE_LIMIT) queue = queue.slice(queue.length - QUEUE_LIMIT);
  await chrome.storage.local.set({ queue });
  return queue.length;
}

async function addStats(result, capture) {
  const { stats } = await chrome.storage.session.get("stats");
  const s = stats || { pages: 0, cars: 0, new: 0, price_changes: 0 };
  s.pages += 1;
  s.cars += result.cars || 0;
  s.new += result.new || 0;
  s.price_changes += result.price_changes || 0;
  await chrome.storage.session.set({
    stats: s,
    last: { at: new Date().toISOString(), url: capture.url, kind: capture.kind, ok: result.ok, message: result.message },
  });
}

async function badge(tabId, text, colour) {
  try {
    await chrome.action.setBadgeBackgroundColor({ color: colour, tabId });
    await chrome.action.setBadgeText({ text, tabId });
  } catch (e) {
    /* tab closed */
  }
}

async function handleCapture(capture, tabId) {
  const { endpoint, paused } = await settings();
  if (paused) return;
  try {
    const reply = await post(endpoint, [capture]);
    const result = (reply.results && reply.results[0]) || { ok: false, message: "No answer" };
    await addStats(result, capture);
    if (result.ok) await badge(tabId, String(result.cars || "✓"), "#1a7f37");
    else await badge(tabId, "!", "#cf222e");
    flushQueue(); // the tracker is up, so send anything waiting
  } catch (e) {
    const n = await enqueue(capture);
    await chrome.storage.session.set({
      last: { at: new Date().toISOString(), url: capture.url, kind: capture.kind, ok: false,
              message: "Tracker not running; saved to the queue." },
    });
    await badge(tabId, String(n), "#9a6700");
  }
}

let flushing = false;
async function flushQueue() {
  if (flushing) return { sent: 0 };
  flushing = true;
  let sent = 0;
  try {
    const { endpoint } = await settings();
    let queue = await getQueue();
    while (queue.length) {
      const capture = queue[0];
      const reply = await post(endpoint, [capture]); // throws if the tracker is down: try again later
      await addStats((reply.results && reply.results[0]) || {}, capture);
      queue = (await getQueue()).filter((c) => !(c.url === capture.url && c.captured_at === capture.captured_at));
      await chrome.storage.local.set({ queue });
      sent += 1;
    }
  } catch (e) {
    /* still offline */
  } finally {
    flushing = false;
  }
  return { sent };
}

async function status() {
  const { endpoint } = await settings();
  try {
    const res = await fetch(`${endpoint}/status`);
    return { connected: res.ok, endpoint, ...(await res.json()) };
  } catch (e) {
    return { connected: false, endpoint };
  }
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "capture" && sender.tab) {
    handleCapture(msg.capture, sender.tab.id);
    return false;
  }
  const actions = { status, flush: flushQueue };
  if (actions[msg.type]) {
    actions[msg.type]().then(sendResponse);
    return true; // answer asynchronously
  }
  return false;
});

chrome.alarms.create("flush", { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener((a) => {
  if (a.name === "flush") flushQueue();
});
