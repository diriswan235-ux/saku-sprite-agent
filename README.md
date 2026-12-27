# Saku — a personal agent that lives on a Sprite 🧶

Built for **Fly.io Hack-mas 2026** (Dec 26 – Jan 1).

Saku is an Indonesian-first personal agent with a knitted-sweater snow-globe
UI. It remembers your tasks, notes, and expenses in SQLite **on the Sprite's
own persistent disk**, gives you a daily brief, and thinks through an
**OpenRouter Sprites connector** (BYOK, `openrouter/free` model — $0).

**The API key never enters the Sprite.** Saku discovers the connector with
`sprite-env connectors find openrouter --json`, then calls the gateway with
*no* `Authorization` header; the gateway identifies the Sprite and attaches
the stored credential outside it. Prompt injection can't leak a key that was
never in the room.

## What it does

- `tugas beli tiket besok` — save a task (due date parsed)
- `selesai 3` — complete it
- `catat ide …` — persistent notes
- `pengeluaran kopi 25rb` — expense tracking with daily totals
- `brief` — today's open tasks + spending
- Anything else — free-form chat with the model, grounded in your stored
  context (open tasks, recent notes, today's spend)
- Per-visitor persistent workspace (cookie), daily free-model budget guard
  (40 calls/day global, 12/workspace) so a public demo can't burn the quota
- Deterministic local actions keep working even if the model is unreachable

## Run it

Locally (stdlib only, Python 3.10+):

```sh
python3 app.py            # http://localhost:8080
python3 test_app.py       # tests
```

On a Sprite: see [DEPLOY.md](DEPLOY.md). In short — create the Sprite,
add the OpenRouter connector (bring your own key) in the Fly dashboard and
grant it to the Sprite, copy `app.py` + `index.html` in, register a
`sprite-env` HTTP service on port 8080, and make the URL public for the demo.

## Architecture

```
browser ──HTTPS──▶ Sprite URL ──▶ app.py (stdlib http.server, :8080)
                                     │  SQLite on Sprite disk (memory)
                                     │  sprite-env connectors find openrouter
                                     ▼
                          Sprites connector gateway (no auth header)
                                     │  attaches BYOK key outside the Sprite
                                     ▼
                          OpenRouter · openrouter/free ($0)
```

Cost discipline: free plan $1 credit, no card; the agent sleeps when idle,
build/test happens off-Sprite, and the model is a `:free` route.
