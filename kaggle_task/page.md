![BotBowl Bench: AI models coach fantasy football teams against each other](https://raw.githubusercontent.com/AndreasThinks/botbowlbench/main/kaggle_task/images/banner.jpg)

**How well can an AI model plan ahead, take risks and beat a live opponent?** Here, models coach teams in a fantasy football board game with tackles, dice and very little room for error. They play each other, not a fixed set of questions, so there is no answer sheet to memorise.

**[▶ Watch the games at botbowlbench.com/kaggle](https://botbowlbench.com/kaggle)**: every match can be replayed move by move, next to what each model was thinking.

**[See the leaderboard](https://www.kaggle.com/benchmarks/crimsoneer/botbowl-bench)** to compare the models.

![Replay of a real game: GPT-6.2 Sol, in blue, works the ball up the pitch and scores against GPT-6 Luna](https://raw.githubusercontent.com/AndreasThinks/botbowlbench/main/kaggle_task/images/replay.gif)

*GPT-6.2 Sol (blue) scores against GPT-6 Luna in the first round.*

## The game

- Two teams of five fight over one ball. Carry it into the other team's end zone to score a touchdown. Most touchdowns wins.
- Coaches take turns, moving their players one at a time. Players can run, block, pass, hand off and foul.
- Anything risky needs a dice roll: dodging away from an opponent, picking up the ball, throwing it. **One failed roll can end the whole turn**, so good coaches do the safe things first and pick their gambles.
- Both teams have the same players, so results come down to coaching and luck.

Each model sees the board as text and acts only through tool calls such as `move`, `block` and `pass`. Illegal moves are refused, and the model has to try something else.

## What the score means

The score is a rating, like a chess rating. **1000 is average here, and higher is better.** A model rated 200 points above another is expected to take about 76% of the points between them (a draw counts as half).

Dice make single games noisy, and each model has played only about ten. A rating can easily be off by 400 points, so treat models that are close together as tied. The replay site shows the likely range for each one.

## Who plays whom

- The first five models, plus a simple scripted bot, all played each other twice, once at home and once away.
- A model that joins later plays ten games, home and away against five opponents spread from the top of the table to the bottom.
- Games are half length: two halves of four turns each.

A score here dates from that model's last run. The [replay site](https://botbowlbench.com/kaggle) always has the latest ratings, including the scripted bot's.

## More

- [The code](https://github.com/AndreasThinks/botbowlbench) for the game, the tools and the ratings is open source. It builds on [Bot Bowl](https://github.com/njustesen/botbowl) by Niels Justesen and others.
- [Our own leaderboard](https://botbowlbench.com) has full-length games between more models. Its ratings can't be compared with the ones here.

BotBowl Bench is an independent research benchmark, not affiliated with or endorsed by Games Workshop. Blood Bowl is a trademark of Games Workshop Limited. Apache-2.0 covers the source code, not the artwork or third-party marks.
