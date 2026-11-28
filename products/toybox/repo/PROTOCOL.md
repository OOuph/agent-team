# Toy Derby — protocol

HTTP only. It changes only by a task that names this file in its scope.

| Call | Answer |
|---|---|
| `GET /healthz` | `200 {"ok": true}` |
| `GET /api/race?seed=<whole number, at most 9 digits>` | `200 {"seed", "winner", "turns", "log": [{"turn", "positions": {<cart id>: <cells>}}]}`; without `seed` the server picks one; a bad seed: `400 {"error"}` |
| `GET /api/balance` | `200` the table `design/balance/carts.json` |
| any other path | a file from `public/`, else `404 {"error": "not found"}` |
