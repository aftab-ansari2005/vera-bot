# How to run, test, deploy and submit

Requires Python 3.10+. No packages to install (standard library only).

## 1. Run locally
```
python server.py                 # http://localhost:8080  (set PORT to change)
```
Optional: set `ANTHROPIC_API_KEY` to turn on LLM answers for open merchant questions in `/v1/reply`.

## 2. Self-test (no LLM needed)
```
python selfcheck.py ../challenge-pack/dataset
```
This composes about 325 messages, checking for grounded numbers, one CTA, taboo words, send_as and determinism. It then runs the HTTP flows: context versioning, tick, auto-reply, intent, hostile, off-topic and slot pick.
```
python preview.py ../challenge-pack/dataset      # read every composed message
```

## 3. Build the real `submission.jsonl` (30 test pairs)
The 30 canonical pairs come from the organisers' generator. Run it from the challenge pack:
```
cd ../challenge-pack/dataset
python generate_dataset.py --seed-dir . --out ../../expanded
cd ../../vera-bot
python make_submission.py ../expanded submission.jsonl
```
`submission_seed_preview.jsonl` is the same output on the 25 seed triggers, for a quick look.

## 4. The organisers' judge simulator
In `challenge-pack/judge_simulator.py`, set `BOT_URL` and your LLM provider/key in the config block at the top. Then run it while `server.py` is up.

## 5. Deploy (any host with a public URL)
Every option below runs `python server.py` and reads `PORT`.
- **Render:** push this folder to GitHub, choose New → Web Service, and it picks up `render.yaml`.
- **Railway / Heroku-style hosts:** the `Procfile` is included.
- **Quick test from your PC:** `ngrok http 8080`.

Keep **one instance** running (state is in memory) and don't let it sleep during the test window. On Render's free tier the service sleeps, so use a paid instance or keep it warm.

## 6. Before submitting
- Set `VERA_TEAM_NAME`, `VERA_TEAM_MEMBERS` and `VERA_CONTACT_EMAIL` as environment variables on your host. They show up in `/v1/metadata`.
- Check `https://<your-host>/v1/healthz` and `/v1/metadata` in a browser.
- Submit the base URL (e.g. `https://vera-bot.onrender.com`) on the challenge page.
