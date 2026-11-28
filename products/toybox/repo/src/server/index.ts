// HTTP server of the toy game: static client from public/, a health check, and one API call that runs a race.
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { dirname, extname, join, normalize, resolve } from "node:path";
import { runRace } from "../shared/engine.js";
import { loadBalance } from "../shared/balance.js";
import { parseSeed } from "../shared/seed.js";

const PORT = Number(process.env.PORT || 3200);
const HOST = process.env.HOST || "127.0.0.1";
const PUBLIC_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..", "public");
const TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
};

function log(level: string, msg: string): void {
  console.log(`${new Date().toISOString()} ${level} ${msg}`);
}

function sendJson(res: ServerResponse, status: number, body: unknown): void {
  res.writeHead(status, { "content-type": TYPES[".json"] });
  res.end(JSON.stringify(body));
}

async function handle(req: IncomingMessage, res: ServerResponse): Promise<void> {
  const url = new URL(req.url || "/", `http://${req.headers.host || "localhost"}`);
  if (url.pathname === "/healthz") return sendJson(res, 200, { ok: true });
  if (url.pathname === "/api/race") {
    const seed = parseSeed(url.searchParams.get("seed"));
    if (seed === null) return sendJson(res, 400, { error: "seed must be a whole number of at most 9 digits" });
    return sendJson(res, 200, runRace(loadBalance(), seed));
  }
  if (url.pathname === "/api/balance") return sendJson(res, 200, loadBalance());
  const rel = normalize(url.pathname === "/" ? "/index.html" : url.pathname);
  const file = join(PUBLIC_DIR, rel);
  if (!file.startsWith(PUBLIC_DIR)) return sendJson(res, 403, { error: "forbidden" });
  try {
    const body = await readFile(file);
    res.writeHead(200, { "content-type": TYPES[extname(file)] || "application/octet-stream" });
    res.end(body);
  } catch {
    sendJson(res, 404, { error: "not found" });
  }
}

const server = createServer((req, res) => {
  handle(req, res).catch((err) => {
    log("ERROR", `${req.url}: ${err}`);
    sendJson(res, 500, { error: "server error" });
  });
});

server.listen(PORT, HOST, () => log("INFO", `toy-derby listens on http://${HOST}:${PORT}`));

for (const sig of ["SIGINT", "SIGTERM"] as const) {
  process.on(sig, () => {
    log("INFO", `${sig}: closing`);
    server.close(() => process.exit(0));
  });
}
