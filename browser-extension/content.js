// Reads the page you have open and hands a copy to the extension's background worker.
//
// Robots.txt rule: this script never navigates, clicks, scrolls, paginates, opens tabs or fetches
// anything. It only reads the DOM that your own browsing has already loaded.
/* global SITES, siteForUrl */
(() => {
  const site = siteForUrl(location.href);
  if (!site) return;

  const SETTLE_MS = 1500; // wait for the page to stop changing before reading it
  const LISTING_GIVE_UP_MS = 15000; // send a listing page anyway after this long
  const STRIP = 'script:not([type="application/ld+json"]), style, noscript, svg, iframe, link, template, video, canvas';

  let lastUrl = null;
  let lastSignature = null;
  // The adverts last sent from a results page. Sites that change page without reloading (Autotrader) update the
  // address before the new results arrive, so after the address changes, a page showing exactly these adverts
  // still holds the previous search's cars and isn't sent.
  let sentLinks = null;
  let staleLinks = null;
  let pageStartedAt = Date.now();
  let timer = null;

  function snapshot() {
    const clone = document.documentElement.cloneNode(true);
    clone.querySelectorAll(STRIP).forEach((el) => {
      // Scripts are never run by the tracker; some sites' embedded JSON (keepScriptsWith) is read as data.
      const keep = el.tagName === "SCRIPT" && site.keepScriptsWith && el.textContent.includes(site.keepScriptsWith);
      if (!keep) el.remove();
    });
    clone.querySelectorAll("img").forEach((img) => {
      img.removeAttribute("srcset");
      img.removeAttribute("sizes");
    });
    return "<!doctype html>\n" + clone.outerHTML;
  }

  function listingLinks() {
    const ids = new Set();
    document.querySelectorAll(site.listingLink).forEach((a) => ids.add(a.href.split("?")[0].split("#")[0]));
    return [...ids].sort().join(" ");
  }

  function signature(kind) {
    if (kind === "search") {
      const links = listingLinks();
      if (!links) return null; // nothing to send until cars have loaded
      if (staleLinks !== null && links === staleLinks) return null; // still the previous page's cars
      staleLinks = null;
      sentLinks = links;
      return `search:${links}`;
    }
    const h1 = document.querySelector("h1");
    const title = h1 ? h1.textContent.trim() : "";
    const hasPrice = /£\s?\d/.test(document.body ? document.body.innerText : "");
    const waitedTooLong = Date.now() - pageStartedAt > LISTING_GIVE_UP_MS;
    if (!(title && hasPrice) && !waitedTooLong) return null;
    return `listing:${title}:${hasPrice}`;
  }

  async function paused() {
    try {
      const { paused } = await chrome.storage.local.get("paused");
      return Boolean(paused);
    } catch (e) {
      return false; // the extension was reloaded; this old copy of the script is orphaned
    }
  }

  async function check() {
    timer = null;
    const url = location.href;
    if (url !== lastUrl) {
      // A new page, including in-page navigation on sites that don't reload.
      staleLinks = sentLinks;
      lastUrl = url;
      lastSignature = null;
      pageStartedAt = Date.now();
    }
    const kind = site.pageKind(url);
    if (!kind) return;
    const sig = signature(kind);
    if (!sig || sig === lastSignature) return;
    if (await paused()) return;
    lastSignature = sig;
    const capture = {
      site: site.id,
      kind,
      url,
      title: document.title,
      captured_at: new Date().toISOString(),
      html: snapshot(),
    };
    try {
      chrome.runtime.sendMessage({ type: "capture", capture });
    } catch (e) {
      // Extension reloaded or removed: stop quietly.
      observer.disconnect();
    }
  }

  function schedule() {
    if (timer) clearTimeout(timer);
    timer = setTimeout(check, SETTLE_MS);
  }

  const observer = new MutationObserver(schedule);
  observer.observe(document.documentElement, { childList: true, subtree: true });
  window.addEventListener("popstate", schedule);
  // Listing pages that never settle (ads, carousels) still get read once.
  setInterval(() => {
    if (location.href !== lastUrl || !lastSignature) schedule();
  }, 5000);
  schedule();
})();
