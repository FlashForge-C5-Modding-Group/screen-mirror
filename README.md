# Screen Mirror

An OpenCreator plugin to see and touch the printer's screen from anywhere, through a link of your own. It works with any of the touchscreens (HappyScreen, GrumpyScreen, HelixScreen), as it reads the screen itself.

The printer connects out to a small relay that you host for free on Cloudflare, so no port has to be opened at home. Nothing is read or sent while nobody is looking.

> **Whoever has the link can use the printer**, heaters and motors included, and nobody may be next to it. Treat the link like a password. Set `touch: no` to only look.

## 1. The relay (once)

You need a free Cloudflare account and [Node.js](https://nodejs.org) on a computer. Download this repository there first.

```sh
cd relay
npx wrangler login
npx wrangler deploy
```

It ends with an address like `https://screen-mirror.YOURNAME.workers.dev`.

## 2. The printer

It needs a printer with 512 MB of memory; `oc-plugin` refuses to install it on one with 256 MB. Over SSH, on the printer itself (also when it is tunneled):

```sh
oc-plugin install screen-mirror
```

Then open `screen-mirror.cfg` in Fluidd or Mainsail (next to `printer.cfg`) and set the address:

```
link: https://screen-mirror.YOURNAME.workers.dev
```

A few seconds later the plugin has added a long random key to it. Reload the file and open that whole link in a browser, on a phone too.

- **Turn it off:** empty `link:`.
- **Get another key**, so the old link stops working: remove the key from the end of the link.
- **See what it does:** `oc-plugin logs screen-mirror -f`

## How it works

`bin/screen_mirror.py` (only Python's own library) compares the framebuffer with what it sent last, and sends the rows that changed. It waits for the browser to have drawn one picture before it sends the next, stays under about a fifth of one core, and runs at the lowest priority. Touches are written to the touch device as its driver would. A finger is lifted by itself when the browser goes away.

`relay/worker.js` passes messages between one printer and up to eight browsers. It keeps nothing.

## Tests

```sh
python3 tests/test_screen_mirror.py
cd relay && npx wrangler dev   # a relay on this computer, for link: http://ADDRESS:8787
```
