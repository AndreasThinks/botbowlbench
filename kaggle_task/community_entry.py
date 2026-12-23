# %% [markdown]
# # Bot Bowl community entry
#
# Your entry coaches a team of a turn-based, dice-driven football board game. It is one of these:
#
# - a **Kaggle model with your strategy notes** added to its instructions,
# - **your own model**, such as a fine-tune, from a public Hugging Face repository, served on this notebook's GPU,
# - **your own bot**: Python code that picks the moves, on its own or asking a Kaggle model.
#
# It plays 10 short games against five models of the Bot Bowl league, spread across the league's ratings, home and
# away. The games run on your own Kaggle quota, the opponents' side included.
#
# **How to enter:** register at [botbowlbench.com/community](https://botbowlbench.com/community). The site gives you
# this notebook with your entry filled in, and the steps to run it: once, as a benchmark task. Then publish the task and
# give the site its address. The site then reads the run straight from Kaggle and checks it: the code
# must be exactly this notebook with your entry in the first cell, and every game is replayed through the game engine
# to confirm its score. Only the first run after you register counts.
#
# Don't change anything below the first cell: a changed notebook can't be verified.

# %%
# Your entry, as registered. With a Kaggle MODEL the task runs only with that model: a run with any other stops before
# playing. BOT is the bot's code. It runs in a process of its own that sees the game as a model does and can't reach the
# engine, the dice, the results or the network.
ENTRY = "your-entry"
MODEL = "google/gemini-3.8-flash"
TOKEN = "from-the-site"
STRATEGY = ""
BOT = ""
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
             description="A community entry in the Bot Bowl league: a model with its coach's strategy notes, the "
                         "entrant's own model or their bot plays 10 short games against league models. Score: Elo-scale rating with its 95% range. "
                         "Entries and replays: https://botbowlbench.com/community")
def bot_bowl_community_entry(llm) -> tuple[float, float]:
    seat = kaggle.entry_seat(MODEL, BOT, llm.model)     # stops here if this notebook can't play the entry
    # the dice of every game depend on a salt the site hands out now, so they can't be known before the run
    salt = kaggle.community_salt(ENTRY, TOKEN)
    stored = kaggle_pool.load(kaggle.SETTINGS["turns_per_half"], more=kaggle_pool.fetch())
    name = kaggle_pool.entry_key(MODEL, ENTRY)
    fixtures = kaggle_pool.fixtures(name, stored, kbench.llms)
    print(f"{name} plays: {fixtures}")
    played = kaggle.play(MODEL, fixtures, kbench.llms,
                         entry={"id": ENTRY, "strategy": STRATEGY, "salt": salt, "seat": seat})
    kaggle.log_games(llm, played)
    print(kaggle_pool.show(stored + played))
    return kaggle_pool.rating(name, stored + played)


# %%
run = bot_bowl_community_entry.run(kbench.llm)

# %%
# The engine checkout isn't an output worth keeping; the replays in botbowl-data are.
import shutil
shutil.rmtree(ENGINE, ignore_errors=True)
