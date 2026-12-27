# Deploy Saku to a Sprite ($0 path)

Budget rules: **no credit card**, free-plan $1 credit, `openrouter/free`
model, build/test off-Sprite, Sprite only runs the demo and sleeps idle.

## 1. Fly.io account + CLI (browser step)

Sign up at fly.io (Google login). Do **not** add a card — the $1 no-card
credit covers the hackathon window; adding a card switches billing rules.

```sh
curl -L https://fly.io/install.sh | sh
fly auth login
fly sprites create --skip-console saku-agent
```

## 2. OpenRouter connector (BYOK — dashboard step)

Fly dashboard → your organization → **Connectors** → **Add connection** →
**OpenRouter** → **bring your own key** (paste one key from your pool;
never the managed connector, that bills Fly) → grant access to the
`saku-agent` Sprite (name prefix `saku-agent`) → Save.

The key is stored encrypted in the org, never on the Sprite.

## 3. Copy the app in + register the service

```sh
fly sprites file push -s saku-agent -p app.py index.html /home/sprite/saku/
# pushed files land root-owned 660; fix inside the Sprite:
fly sprites exec -s saku-agent -- sh -c 'sudo chown -R sprite:sprite /home/sprite/saku'
fly sprites exec -s saku-agent -- sprite-env connectors find openrouter --json
# expect: match = connected, gateway_base_url present
fly sprites exec -s saku-agent -- sprite-env services create saku \
  --cmd python3 --args "/home/sprite/saku/app.py" --http-port 8080 \
  --dir /home/sprite/saku
fly sprites exec -s saku-agent -- curl -s localhost:8080/healthz
fly sprites exec -s saku-agent -- curl -s localhost:8080/api/status
```

## 4. Public demo URL

```sh
fly sprites info saku-agent              # URL + auth mode
fly sprites config update saku-agent --url-auth public
```

Open the URL, run the demo
script in SUBMIT.md, record the short demo video.

## 5. Verify the key stayed outside

```sh
fly sprites exec -s saku-agent -- env | grep -iE 'openrouter|api_key' || echo CLEAN
```

Expected: `CLEAN`. Saku calls the gateway with no Authorization header.

## 6. Submit before midnight PST, Jan 1 2027

Post the demo on X tagging @flydotio, then fill the Hack-mas form
(linked from fly.io/hackmas) with the code link, demo link, and the
description in SUBMIT.md.
