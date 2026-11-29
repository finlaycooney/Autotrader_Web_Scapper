# Car Price Tracker capture (Chrome extension)

Reads the Autotrader pages you open yourself and sends the cars on them to the price tracker running on your computer (`python -m tracker capture`). It never opens, loads, scrolls or fetches pages on its own, and it only talks to `127.0.0.1`.

Install: `chrome://extensions` → Developer mode → **Load unpacked** → pick this folder.

See "Capture cars while you browse" in the repository's main README for how to use it and how to add sites.

| File | What it does |
| --- | --- |
| `sites.js` | The sites it reads and how to tell results pages from adverts |
| `content.js` | Runs on those pages: waits for them to settle, copies the page (scripts and images stripped) |
| `background.js` | Posts copies to the tracker, or queues them when it isn't running |
| `popup.*` | Status, pause, queue export |
