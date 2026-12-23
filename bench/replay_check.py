"""
Replays a recorded game through the engine, to confirm its result without trusting whoever ran it.

A game is fully decided by its settings, its dice seed and the actions the two seats handed to the engine
(``GameSession.engine_actions``). Feeding the same actions, in order, to a fresh game with the same seed reproduces
every dice roll and so the score. If the actions run out before the final whistle, or some are left over after it,
the record doesn't belong to that game. Actions the engine refused in the real game are handed over again here, and it
refuses them the same way.
"""
from typing import List, Optional

from botbowl.core.model import Action, Agent, Square
from botbowl.core.table import ActionType


class ReplayError(ValueError):
    """The recorded actions don't replay into a finished game."""


class _Replayer(Agent):
    def __init__(self, name: str, feed: "_Feed"):
        super().__init__(name, human=False)
        self.feed = feed

    def new_game(self, game, team):
        pass

    def end_game(self, game):
        pass

    def act(self, game):
        return self.feed.next(game)


class _Feed:
    def __init__(self, actions: List[Optional[list]]):
        self.actions = list(actions)
        self.used = 0

    def next(self, game):
        if self.used >= len(self.actions):
            raise ReplayError(f"the record ran out after {self.used} actions, before the game was over")
        rec = self.actions[self.used]
        self.used += 1
        if rec is None:
            return None
        try:
            kind, x, y, who = rec
            action_type = ActionType[kind]
        except (TypeError, ValueError, KeyError):
            raise ReplayError(f"action {self.used} is not a valid record: {rec!r}")
        player = None
        if who:
            team = game.state.home_team if who[0] == "H" else game.state.away_team
            player = next((p for p in team.players if str(p.nr) == who[1:]), None)
            if player is None:
                raise ReplayError(f"action {self.used} names a player who isn't on the team: {who}")
        # handed over as recorded, allowed or not: the engine treats it exactly as it did in the real game
        return Action(action_type, position=None if x is None else Square(x, y), player=player)


def replay(actions: List[Optional[list]], seed: int, game_mode: str = "5", team: str = "human",
           turns_per_half: Optional[int] = None) -> dict:
    """Plays ``actions`` through a fresh game. Returns {"home_score", "away_score", "actions"}; raises
    :class:`ReplayError` if they don't make one complete, legal game."""
    from bench.session import GameSession

    if not isinstance(actions, list) or not actions:
        raise ReplayError("the game has no recorded actions")
    feed = _Feed(actions)
    session = GameSession("replay-check", "Home", "Away", game_mode=str(game_mode), team_file=team, seed=seed,
                          turns_per_half=turns_per_half, record_frames=False)
    game = session.game
    game.home_agent, game.away_agent = _Replayer("Home", feed), _Replayer("Away", feed)
    try:
        game.init()
    except ReplayError:
        raise
    except Exception as e:   # the engine refused something the record asked for
        raise ReplayError(f"the engine stopped at action {feed.used}: {type(e).__name__}: {e}")
    if not game.state.game_over:
        raise ReplayError("the replayed game didn't finish")
    if feed.used != len(feed.actions):
        raise ReplayError(f"{len(feed.actions) - feed.used} recorded actions are left over after the final whistle")
    return {"home_score": game.state.home_team.state.score, "away_score": game.state.away_team.state.score,
            "actions": feed.used}
