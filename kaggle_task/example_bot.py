"""An example bot for a community entry (https://botbowlbench.com/community). Copy it and make it better.

The harness calls act(view) whenever your team has something to decide, and does the one tool call you return. The tools
are the ones the models use: move, block, blitz, pass_ball, handoff, foul, end_turn and take_action, which picks any
option in view["legal"]. Whatever you keep in global variables lasts for one game. ask(prompt) returns the reply of the
model you registered, if any.

Try it at home:  python -m bench.bot_sandbox kaggle_task/example_bot.py
"""
# The best block result first
DICE = ["SELECT_DEFENDER_DOWN", "SELECT_DEFENDER_STUMBLES", "SELECT_PUSH", "SELECT_BOTH_DOWN", "SELECT_ATTACKER_DOWN"]


def call(tool, **arguments):
    return {"tool": tool, "arguments": arguments}


def distance(a, b):
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def act(view):
    legal = {option["action"]: option for option in view["legal"]}
    if view["last_result"] and view["last_result"].startswith("ILLEGAL") and "END_TURN" in legal:
        return call("end_turn")
    if any(name.startswith("START_") for name in legal):
        return choose_player(view, legal)
    return decide(view, legal)


def choose_player(view, legal):
    """My turn: what does which player do next?"""
    players = {p["id"]: p for p in view["players"]}
    # 1. blocks where I pick from two dice or more
    for me in legal.get("START_BLOCK", {}).get("players", []):
        for them in view["players"]:
            if not them["mine"] and them["standing"] and distance(players[me]["at"], them["at"]) == 1 \
                    and players[me]["st"] > them["st"]:
                return call("block", player_id=me, target_id=them["id"])
    ball = view["ball"]
    if ball and view["moves"]:
        carrier = ball["carried_by"]
        if carrier in view["moves"]:
            # 2. the ball carrier runs for the endzone, as far as is safe
            x, y, chance = max(view["moves"][carrier], default=(0, 0, 0),
                               key=lambda m: 3 * m[2] - abs(m[0] - view["score_x"]))
            if chance > 0.6:
                return call("move", player_id=carrier, x=x, y=y)
        elif carrier is None:
            # 3. whoever is most likely to reach a loose ball picks it up
            tries = [(m[2], me, m) for me, moves in view["moves"].items() for m in moves if m[:2] == ball["at"]]
            if tries and max(tries)[0] > 0.4:
                _, me, (x, y, _) = max(tries)
                return call("move", player_id=me, x=x, y=y)
        # 4. the others take safe squares near the ball
        for me, moves in view["moves"].items():
            safe = [m for m in moves if m[2] > 0.99 and m[:2] != ball["at"]]
            if me != carrier and safe:
                x, y, _ = min(safe, key=lambda m: distance(m, ball["at"]))
                if distance((x, y), ball["at"]) < distance(players[me]["at"], ball["at"]):
                    return call("move", player_id=me, x=x, y=y)
    return call("end_turn")


def decide(view, legal):
    """A choice in the middle of something: dice, squares, set-up, re-rolls."""
    if view["decision"] == "Setup":
        formations = [name for name in legal if name.startswith("SETUP_FORMATION_")]
        return call("take_action", action_type="END_SETUP" if view["setup_legal"] else formations[0])
    if "USE_REROLL" in legal:       # only for a failed roll, not for better block dice
        failed = "failed" in (view["last_result"] or "")
        return call("take_action", action_type="USE_REROLL" if failed else "DONT_USE_REROLL")
    for name in DICE + ["HEADS", "RECEIVE", "END_PLAYER_TURN"]:
        if name in legal:
            return call("take_action", action_type=name)
    option = view["legal"][0]
    arguments = {"action_type": option["action"]}
    if option["squares"]:
        arguments["x"], arguments["y"] = option["squares"][len(option["squares"]) // 2]
    elif option["players"]:
        arguments["player_id"] = option["players"][0]
    return call("take_action", **arguments)
