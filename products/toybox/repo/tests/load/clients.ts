// Load script of the toy (`team-play load --clients N --seconds S`): N clients ask the server for races over HTTP for
// S seconds and measure the answer time. Prints ONE JSON line at the end — the line `team-play load` reads.
//
//   npx tsx tests/load/clients.ts --base-url http://127.0.0.1:3200 --clients 5 --seconds 5 --rate 2
//
// Output keys are the ones the dispatcher's starter script uses:
// {"clients","connected","seconds","messages","samples","p50_ms","p95_ms","max_ms","errors","disconnects","rejected"}
const DEFAULT_BASE_URL = process.env.BASE_URL || "http://127.0.0.1:3200";
const DEFAULT_CLIENTS = 5;
const DEFAULT_SECONDS = 5;
const DEFAULT_RATE = 2;            // requests per second per client
const REQUEST_TIMEOUT_MS = 5000;

function arg(name: string, dflt: string): string {
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : dflt;
}

function percentile(sorted: number[], p: number): number {
  if (!sorted.length) return 0;
  return sorted[Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1))];
}

async function main(): Promise<void> {
  const base = arg("base-url", DEFAULT_BASE_URL).replace(/\/$/, "");
  const clients = Math.max(1, parseInt(arg("clients", String(DEFAULT_CLIENTS)), 10));
  const seconds = Math.max(1, parseInt(arg("seconds", String(DEFAULT_SECONDS)), 10));
  const rate = Math.max(0.1, parseFloat(arg("rate", String(DEFAULT_RATE))));
  const stopAt = Date.now() + seconds * 1000;
  const times: number[] = [];
  let connected = 0, messages = 0, errors = 0, rejected = 0;

  async function client(i: number): Promise<void> {
    let first = true;
    let n = 0;
    while (Date.now() < stopAt) {
      const t0 = Date.now();
      try {
        const res = await fetch(`${base}/api/race?seed=${i * 100000 + n + 1}`, { signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) });
        await res.arrayBuffer();
        if (res.ok) {
          if (first) connected += 1;
          first = false;
          messages += 1;
          times.push(Date.now() - t0);
        } else {
          rejected += 1;
        }
      } catch {
        errors += 1;
      }
      n += 1;
      const wait = 1000 / rate - (Date.now() - t0);
      if (wait > 0) await new Promise((r) => setTimeout(r, wait));
    }
  }

  await Promise.all(Array.from({ length: clients }, (_, i) => client(i)));
  times.sort((a, b) => a - b);
  console.log(JSON.stringify({
    clients, connected, seconds, messages, samples: times.length,
    p50_ms: percentile(times, 50), p95_ms: percentile(times, 95), max_ms: times.length ? times[times.length - 1] : 0,
    errors, disconnects: 0, rejected,
  }));
  process.exit(errors > 0 || connected < clients ? 1 : 0);
}

main();
