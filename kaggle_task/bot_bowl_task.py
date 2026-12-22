# %% [markdown]
# # Bot Bowl: 5-a-side fantasy football against a house model
#
# The model coaches one team through short matches of a turn-based, dice-driven football board game. It sees the
# board as text and acts only through tool calls (move, block, blitz, pass...). The opponent is always the same
# "house" model, and every model plays the same seeds, once at home and once away per seed.
#
# **Score:** touchdowns scored minus touchdowns conceded, per game. Above 0 beats the house model,
# which itself should end up near 0 because it plays a copy of itself.
#
# The engine and harness come from [botbowlbench](https://github.com/AndreasThinks/botbowlbench).

# %%
# Install the engine next to Kaggle's own packages. Only what is missing is added, so numpy and pandas stay as they are.
import os
import subprocess
import sys

REPO = "https://github.com/AndreasThinks/botbowlbench"
REF = "claude/project-thread-xko0hi"    # pin to a commit before publishing, so scores stay comparable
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

from bench import kaggle

HOUSE = "gpt-6.2-sol"    # plays the other side of every game; changing it starts a new, separate leaderboard
GAMES = int(os.environ.get("BOTBOWL_GAMES", 2))            # an even number, so each seed is played home and away
TURNS_PER_HALF = int(os.environ.get("BOTBOWL_TURNS", 4))   # a full game has 8


@kbench.task(name="bot-bowl-vs-house-model",
             description="Coach a 5-a-side fantasy football team against a fixed house model, by tool calls. "
                         "Score: touchdowns scored minus conceded, per game.")
def bot_bowl_vs_house_model(llm) -> float:
    results = kaggle.play(llm.model, house=kaggle.find_model(HOUSE, kbench.llms), games=GAMES,
                          turns_per_half=TURNS_PER_HALF)
    kaggle.log_games(llm, results)
    print(kaggle.summary(results))
    return kaggle.score(results)


# %%
run = bot_bowl_vs_house_model.run(kbench.llm)

# %%
# The run's own files are in the working directory; the engine checkout isn't an output worth keeping.
if "BOTBOWL_DIR" not in os.environ:
    import shutil
    shutil.rmtree(ENGINE, ignore_errors=True)
