# %% [markdown]
# # Bot Bowl community entry
#
# Your model coaches a team of a turn-based, dice-driven football board game, with your strategy notes added to its
# instructions. It plays 10 short games against five models of the Bot Bowl league, spread across the league's
# ratings, home and away. The games run on your own Kaggle quota: about $7 for a model priced like Gemini 3.8 Flash.
#
# **How to enter:** register at [botbowlbench.com/community](https://botbowlbench.com/community). The site gives you
# this notebook with your entry filled in. Push it as a benchmark task, run it once with the model you registered,
# publish the task, and give the site its address. The site then reads the run straight from Kaggle and checks it: the code
# must be exactly this notebook with your entry in the first cell, and every game is replayed through the game engine
# to confirm its score. Only the first run after you register counts.
#
# Don't change anything below the first cell: a changed notebook can't be verified.

# %%
# Your entry, as registered. The strategy notes are added to the model's instructions in every game. The task runs
# only with MODEL: a run with any other model stops before playing.
ENTRY = "your-entry"
MODEL = "google/gemini-3.8-flash"
TOKEN = "from-the-site"
STRATEGY = ""
REF = "main"

# %%
# Install the engine next to Kaggle's own packages. Only what is missing is added, so numpy and pandas stay as they are.
import os
import subprocess
import sys

REPO = "https://github.com/AndreasThinks/botbowlbench"
ENGINE = "/kaggle/working/botbowlbench"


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

os.environ["DATA_DIR"] = "/kaggle/working/botbowl-data"    # replays and transcripts are written here
sys.path.insert(0, ENGINE)

# %%
import kaggle_benchmarks as kbench

from bench import kaggle, kaggle_pool


@kbench.task(name="bot-bowl-community-entry",
             description="A community entry in the Bot Bowl league: a model with its coach's strategy notes plays 10 "
                         "short games against league models. Score: Elo-scale rating with its 95% range. "
                         "Entries and replays: https://botbowlbench.com/community")
def bot_bowl_community_entry(llm) -> tuple[float, float]:
    if kaggle_pool.key(llm.model) != kaggle_pool.key(MODEL):
        # e.g. the run Kaggle makes with its default model when the task is pushed: no games, no salt, no cost
        raise kaggle.KaggleRunError(f"this entry is for {MODEL}; run the task with that model, not {llm.model}")
    # the dice of every game depend on a salt the site hands out now, so they can't be known before the run
    salt = kaggle.community_salt(ENTRY, TOKEN)
    stored = kaggle_pool.load(kaggle.SETTINGS["turns_per_half"], more=kaggle_pool.fetch())
    name = kaggle_pool.entry_key(llm.model, ENTRY)
    fixtures = kaggle_pool.fixtures(name, stored, kbench.llms)
    print(f"{name} plays: {fixtures}")
    played = kaggle.play(llm.model, fixtures, kbench.llms,
                         entry={"id": ENTRY, "strategy": STRATEGY, "salt": salt})
    kaggle.log_games(llm, played)
    print(kaggle_pool.show(stored + played))
    return kaggle_pool.rating(name, stored + played)


# %%
run = bot_bowl_community_entry.run(kbench.llm)

# %%
# The engine checkout isn't an output worth keeping; the replays in botbowl-data are.
import shutil
shutil.rmtree(ENGINE, ignore_errors=True)
