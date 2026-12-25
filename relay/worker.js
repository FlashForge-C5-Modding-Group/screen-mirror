// Between one printer and the browsers that look at its screen. The key in the
// link is all that lets anybody in, on either side. Nothing is kept.
import { DurableObject } from "cloudflare:workers";
import page from "./page.html";

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const [, key, end, more] = url.pathname.split("/");
    if (!/^[\w-]{32,64}$/.test(key || "") || more !== undefined || (end !== undefined && end !== "ws")) {
      return new Response("Screen Mirror relay. Open the link in your printer's screen-mirror.cfg.\n", {
        status: url.pathname === "/" ? 200 : 404,
      });
    }
    if (end === "ws") {
      if (request.headers.get("Upgrade") !== "websocket") {
        return new Response("a websocket\n", { status: 426 });
      }
      // a page of another site has no business here
      const origin = request.headers.get("Origin");
      if (origin && new URL(origin).host !== url.host) {
        return new Response("no\n", { status: 403 });
      }
      return env.SCREEN.get(env.SCREEN.idFromName(key)).fetch(request);
    }
    return new Response(page, {
      headers: {
        "Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy":
          "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
      },
    });
  },
};

const VIEWERS = 8;

export class Screen extends DurableObject {
  async fetch(request) {
    const role = new URL(request.url).searchParams.get("role") === "printer" ? "printer" : "viewer";
    if (role === "viewer" && this.ctx.getWebSockets("viewer").length >= VIEWERS) {
      return new Response("too many\n", { status: 429 });
    }
    if (role === "printer") {
      for (const old of this.ctx.getWebSockets("printer")) {
        old.close(1000, "another one connected");
      }
    }
    const [client, server] = Object.values(new WebSocketPair());
    this.ctx.acceptWebSocket(server, [role]);
    this.tell(null);
    return new Response(null, { status: 101, webSocket: client });
  }

  open(role, except) {
    return this.ctx.getWebSockets(role).filter((ws) => ws !== except && ws.readyState === WebSocket.OPEN);
  }

  send(role, message, except) {
    for (const ws of this.open(role, except)) {
      try {
        ws.send(message);
      } catch {}
    }
  }

  tell(leaving) {
    this.send("printer", JSON.stringify({ t: "viewers", n: this.open("viewer", leaving).length }), leaving);
    this.send("viewer", JSON.stringify({ t: "printer", on: this.open("printer", leaving).length > 0 }), leaving);
  }

  webSocketMessage(ws, message) {
    if (this.ctx.getTags(ws).includes("printer")) {
      this.send("viewer", message);
    } else if (typeof message === "string" && message.length < 200) {
      this.send("printer", message);
    }
  }

  webSocketClose(ws, code) {
    try {
      ws.close(code === 1005 || code === 1006 ? 1000 : code);
    } catch {}
    this.tell(ws);
  }

  webSocketError(ws) {
    this.tell(ws);
  }
}
