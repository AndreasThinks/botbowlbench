# %% [markdown]
# # Bot Bowl: 5-a-side fantasy football, models against models
#
# Two models coach short matches of a turn-based, dice-driven football board game. Each sees the board as text and acts
# only through tool calls (move, block, blitz, pass...).
#
# **Who plays whom:** the first models all play each other, home and away. A model added later plays five models spread
# from the top to the bottom of the current ratings, home and away.
#
# **Score:** a rating on the Elo scale with the half-width of its 95% range, fitted over every game so far. 1000 is
# average. A run plays only the games its model still needs, and reads the others from the site below. A score
# therefore dates from its run: running a model again updates it to the current pool, without replaying anything.
#
# **Watch the games:** every game can be replayed move by move, with the models' reasoning, at
# [botbowlbench.com/kaggle](https://botbowlbench.com/kaggle), which also shows the latest ratings of all models.
#
# The engine and harness come from [botbowlbench](https://github.com/AndreasThinks/botbowlbench).

# %%
# Install the engine next to Kaggle's own packages. Only what is missing is added, so numpy and pandas stay as they are.
import os
import subprocess
import sys

REPO = "https://github.com/AndreasThinks/botbowlbench"
REF = "68833a97621c8875856c8775a0ee8c64e7d27488"    # pinned, so every score comes from the same rules
ENGINE = os.environ.get("BOTBOWL_DIR", "/kaggle/working/botbowlbench")


def sh(*cmd):
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(f"{' '.join(cmd)} failed:\n{out.stdout[-2000:]}\n{out.stderr[-2000:]}")
    return out.stdout.strip()


if not os.path.isdir(ENGINE):
    sh("git", "init", "-q", ENGINE)
    sh("git", "-C", ENGINE, "fetch", "-q", "--depth", "1", REPO, REF)
    sh("git", "-C", ENGINE, "checkout", "-q", "FETCH_HEAD")
    sh(sys.executable, "-m", "pip", "install", "-q", "untangle==1.2.1", "gym==0.26.2", "python-interface==1.6.1",
       "stopit==1.1.2", "mcp>=2.3,<3", "docker", "Flask", "tabulate", "more-itertools", "PyYAML", "requests")
print("engine at", sh("git", "-C", ENGINE, "rev-parse", "--short", "HEAD"), "on Python", sys.version.split()[0])

os.environ.setdefault("DATA_DIR", "/kaggle/working/botbowl-data")    # full game transcripts are written here
sys.path.insert(0, ENGINE)

# %%
import kaggle_benchmarks as kbench

from bench import kaggle, kaggle_pool

TURNS_PER_HALF = int(os.environ.get("BOTBOWL_TURNS", 4))   # a full game has 8; each length has its own ratings


@kbench.task(name="bot-bowl-league",
             description="Coach a 5-a-side fantasy football team against other models, by tool calls. "
                         "Score: Elo-scale rating over all games, with its 95% range. "
                         "Replays and latest ratings: https://botbowlbench.com/kaggle")
def bot_bowl_league(llm) -> tuple[float, float]:
    stored = kaggle_pool.load(TURNS_PER_HALF, more=kaggle_pool.fetch())
    fixtures = kaggle_pool.fixtures(llm.model, stored, kbench.llms)
    print(f"{len(stored)} stored games; {len(fixtures)} to play: {fixtures}")
    played = kaggle.play(llm.model, fixtures, kbench.llms, turns_per_half=TURNS_PER_HALF)
    kaggle.log_games(llm, played)
    print(kaggle_pool.show(stored + played))
    return kaggle_pool.rating(llm.model, stored + played)


# %%
run = bot_bowl_league.run(kbench.llm)

# %%
# The run's own files are in the working directory; the engine checkout isn't an output worth keeping.
if "BOTBOWL_DIR" not in os.environ:
    import shutil
    shutil.rmtree(ENGINE, ignore_errors=True)
