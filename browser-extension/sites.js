// The sites this extension reads. Shared by content.js and popup.js.
//
// To add a site:
//   1. Add an entry below (hosts, pageKind, listingLink).
//   2. Add its URL pattern to "content_scripts" > "matches" in manifest.json.
//   3. Make sure the tracker has an adapter for it in tracker/sites/ (it does the parsing).
// Only add a site you are happy to browse by hand: the extension reads pages you open, nothing more.

/* exported SITES, siteForUrl */
const SITES = [
  {
    id: "autotrader",
    name: "Autotrader",
    hosts: ["autotrader.co.uk"],
    // "search": a results page (cars appear as you scroll); "listing": one advert; null: ignore.
    pageKind(url) {
      const path = new URL(url).pathname;
      if (path.includes("/car-details/")) return "listing";
      if (path.startsWith("/car-search")) return "search";
      return null;
    },
    // Links to single adverts, used to notice when more cars have loaded on a results page.
    listingLink: 'a[href*="/car-details/"]',
  },
  {
    id: "pistonheads",
    name: "PistonHeads",
    hosts: ["pistonheads.com"],
    pageKind(url) {
      const path = new URL(url).pathname;
      if (/^\/buy\/listing\/\d+/.test(path)) return "listing";
      if (path.startsWith("/buy/search")) return "search";
      return null;
    },
    listingLink: 'a[href*="/buy/listing/"]',
  },
];

function siteForUrl(url) {
  let host;
  try {
    host = new URL(url).hostname.toLowerCase();
  } catch (e) {
    return null;
  }
  return SITES.find((s) => s.hosts.some((h) => host === h || host.endsWith("." + h))) || null;
}
