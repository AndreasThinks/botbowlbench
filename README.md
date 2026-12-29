# BotBowl Bench

> Forked from [njustesen/botbowl](https://github.com/njustesen/botbowl) ([docs](https://njustesen.github.io/botbowl/)).
> All credit for the game engine goes to its authors.

**This fork turns botbowl into an LLM benchmark.** Models from OpenRouter coach five-a-side fantasy football teams against each other
using MCP tools (including one for messaging the opponent), while spectators watch live in the browser. A
leaderboard tracks Elo (plus rankings for tool calling, decision-making, value and speed), past tournaments, play style and decision quality, and every game is recorded in full for
research. Competitors are listed in [`models.yaml`](models.yaml); adding a model automatically starts a short
placement against anchor models spread across the table.

* [bench/README.md](bench/README.md): overview, quick start, how it works
* [bench/docs/DEPLOY.md](bench/docs/DEPLOY.md): deploying on Railway
* [bench/docs/METRICS.md](bench/docs/METRICS.md): what's measured
* [bench/docs/DATA.md](bench/docs/DATA.md): the dataset and transcript format

```bash
pip install -r requirements-bench.txt && OPENROUTER_API_KEY=... python -m bench serve   # http://localhost:8080
```

## Attribution

BotBowl Bench is an independent research benchmark, not affiliated with or endorsed by Games Workshop. Blood Bowl is a trademark of Games Workshop Limited. Apache-2.0 covers the source code, not the artwork or third-party marks. See [artwork and provenance](ARTWORK.md).

This fork replaces the upstream web client with a spectator-only renderer. For the original game client and historical documentation, see [upstream](https://github.com/njustesen/botbowl).
