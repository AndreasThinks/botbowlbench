# %% [markdown]
# ![BotBowl Bench](https://raw.githubusercontent.com/AndreasThinks/botbowlbench/main/kaggle_task/images/banner.jpg)
#
# # BotBowl Bench: AI models coach fantasy football
#
# Two models each coach a team of five in a turn-based board game with tackles, dice and one ball. Each model sees the
# board as text and acts only through tool calls (move, block, blitz, pass...). One failed dice roll can end a whole
# turn, so the game rewards planning ahead and taking the right risks.
#
# **[▶ Watch the games](https://botbowlbench.com/kaggle)**: every match can be replayed move by move, next to what each
# model was thinking.
#
# ![A real game: GPT-6.2 Sol scores against GPT-6 Luna](https://raw.githubusercontent.com/AndreasThinks/botbowlbench/main/kaggle_task/images/replay.gif)
#
# ## What the score means
#
# A rating on the Elo scale, as in chess, fitted over every game so far. **1000 is average here, and higher is
# better.** The second number is half the width of the rating's 95% range. It is large, because dice are noisy and
# each model has played only about ten games: treat models that are close together as tied.
#
# ## Who plays whom
#
# The first models all played each other, home and away. A model added later plays five opponents spread from the top to
# the bottom of the ratings, home and away. A run plays only the games its model still needs, and reads the others from
# the replay site. Running a model again therefore updates its score to the current ratings without replaying anything.
#
# BotBowl Bench is an independent research benchmark, not affiliated with or endorsed by Games Workshop. Blood Bowl is a trademark of Games Workshop Limited. Apache-2.0 covers the source code, not the artwork or third-party marks.
#
# ## This notebook
#
# 1. Install the game engine from [botbowlbench](https://github.com/AndreasThinks/botbowlbench), at one fixed version,
#    so every score comes from the same rules.
# 2. Define the task: find the games this model still has to play, play them, and rate the model.
# 3. Run it.

# %% [markdown]
# ## 1. Install the game engine

# %%
# Install the engine next to Kaggle's own packages. Only what is missing is added, so numpy and pandas stay as they are.
import os
import subprocess
import sys

REPO = "https://github.com/AndreasThinks/botbowlbench"
REF = "f957a3282b71f08ffe5aec98296f46e5e8801da8"    # pinned, so every score comes from the same rules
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

# %% [markdown]
# ## 2. Define the task

# %%
import kaggle_benchmarks as kbench

from bench import kaggle, kaggle_pool

TURNS_PER_HALF = int(os.environ.get("BOTBOWL_TURNS", 4))   # a full game has 8; each length has its own ratings


@kbench.task(name="BotBowl Bench",
             description="AI models coach fantasy football teams against each other: plan ahead, take the right risks, "
                         "survive the dice. The score is a chess-style rating (1000 is average, higher is better). "
                         "Watch every game at botbowlbench.com/kaggle")
def botbowl_bench(llm) -> tuple[float, float]:
    stored = kaggle_pool.load(TURNS_PER_HALF, more=kaggle_pool.fetch())
    fixtures = kaggle_pool.fixtures(llm.model, stored, kbench.llms)
    print(f"{len(stored)} stored games; {len(fixtures)} to play: {fixtures}")
    played = kaggle.play(llm.model, fixtures, kbench.llms, turns_per_half=TURNS_PER_HALF)
    kaggle.log_games(llm, played)
    print(kaggle_pool.show(stored + played))
    return kaggle_pool.rating(llm.model, stored + played)


# %% [markdown]
# ## 3. Run it
#
# The log shows each game as it finishes, and then the full ratings table.

# %%
run = botbowl_bench.run(kbench.llm)

# %%
# The run's own files are in the working directory; the engine checkout isn't an output worth keeping.
if "BOTBOWL_DIR" not in os.environ:
    import shutil
    shutil.rmtree(ENGINE, ignore_errors=True)
