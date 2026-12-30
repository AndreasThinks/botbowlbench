"""Workshop link artwork. Only use local sprites and recorded pitch positions."""

from functools import lru_cache
from io import BytesIO
from pathlib import Path
import textwrap

from PIL import Image, ImageDraw, ImageFont

INK, PAPER, ORANGE = "#141816", "#fbf8ed", "#ff632d"
RED, BLUE, LIME = "#ff8b72", "#8aceff", "#efff75"
ASSETS = Path(__file__).parent / "static" / "workshop"
ROLES = {"Catcher": "cricket", "Blitzer": "ram", "Lineman": "boiler", "Thrower": "launcher"}
WEATHER = {"SWELTERING_HEAT": "heat", "VERY_SUNNY": "sunny", "POURING_RAIN": "rain", "BLIZZARD": "blizzard"}


@lru_cache(maxsize=96)
def _font(size, face):
    try:
        return ImageFont.truetype("DejaVu" + face + "-Bold.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


@lru_cache(maxsize=48)
def _asset(name, size=None):
    with Image.open(ASSETS / name) as source:
        im = source.convert("RGBA")
        return im.resize((size, size), Image.Resampling.LANCZOS) if size else im


def _crop(frame, size, span, shift=0):
    state = frame["state"]
    pitch = _asset(WEATHER.get(state.get("weather"), "nice") + ".webp").copy()
    positions = []
    for side in ("away", "home"):
        for player in state[side + "_team"]["players_by_id"].values():
            pos = player.get("position")
            if not pos:
                continue
            positions.append(pos)
            role = ROLES.get(player.get("role"), "boiler")
            status = player.get("state") or {}
            active = player.get("player_id") and player["player_id"] == state.get("active_player_id")
            pose = "fallen" if not status.get("up", True) or status.get("stunned") else "active" if active else "lineup"
            pitch.alpha_composite(
                _asset(f"{pose}/{role}-{side}.png", 76), ((pos["x"] - 1) * 72 - 2, (pos["y"] - 1) * 72 - 2)
            )
    balls = (state.get("pitch") or {}).get("balls") or state.get("balls") or []
    ball = balls[0].get("position") if balls else None
    if ball:
        x, y = ball["x"], ball["y"]
        pitch.alpha_composite(_asset("ball.png", 34), ((x - 1) * 72 + 37, (y - 1) * 72))
    elif positions:
        x, y = (sum(p[k] for p in positions) / len(positions) for k in ("x", "y"))
    else:
        x, y = 8.5, 5
    height = round(span * size[1] / size[0])
    left = max(0, min(pitch.width - span, round((x - 0.5) * 72 - span / 2 + shift)))
    top = max(0, min(pitch.height - height, round((y - 0.5) * 72 - height / 2)))
    return pitch.crop((left, top, left + span, top + height)).resize(size, Image.Resampling.LANCZOS)


def render(card: dict, frames: list[dict]) -> bytes:
    kind = card["kind"]
    if kind == "finish" and len(frames) != 3:
        kind = "scoreboard"
    editorial = kind == "report"
    bg, fg = (PAPER, INK) if editorial else (INK, PAPER)
    im = Image.new("RGB", (1200, 630), bg)
    d = ImageDraw.Draw(im)

    def text(x, y, value, size, width, color=fg, face="Sans", anchor="lm"):
        label = str(value)[:100]
        while size > 20 and d.textlength(label, font=_font(size, face)) > width:
            size -= 1
        font = _font(size, face)
        if d.textlength(label, font=font) > width:
            while label and d.textlength(label + "…", font=font) > width:
                label = label[:-1]
            label += "…"
        d.text((x, y), label, font=font, fill=color, anchor=anchor)

    def mono(x, y, label, size, width, color=fg, anchor="lm"):
        text(x, y, label, size, width, color, "SansMono", anchor)

    if editorial:
        for i in range(0, 1200, 32):
            d.line((i, 0, i, 630), "#ebe6d8")
            d.line((0, i, 1200, i), "#ebe6d8")
    d.rectangle((38, 35, 68, 65), fill=ORANGE)
    mono(53, 49, "×", 27, 28, INK, "mm")
    mono(84, 51, "BOTBOWL BENCH", 28, 480)
    stamp = card.get("stamp", "AI FANTASY FOOTBALL")
    mono(1160, 51, stamp, 26, 610, RED if stamp.startswith("LIVE") else fg, "rm")
    d.line((38, 93, 1162, 93), fill=fg, width=2)
    names = [card.get(k + "_name", k.title()) for k in ("away", "home")]
    scores = [card.get(k + "_score", "–") for k in ("away", "home")]
    phase = card.get("phase", "MATCH CENTRE")
    headline = card.get("headline", "Match centre")

    def scorebar(y):
        text(38, y, names[0], 48, 450, RED)
        mono(600, y, f"{scores[0]} : {scores[1]}", 56, 196, PAPER, "mm")
        text(1160, y, names[1], 48, 450, BLUE, anchor="rm")

    if kind == "finish":
        scorebar(150)
        for j, (frame, span) in enumerate(zip(frames, [540, 405, 365])):
            x = 38 + j * 380
            im.paste(_crop(frame, (366, 256), span, (j - 1) * 38), (x, 204))
            d.rectangle((x, 460, x + 365, 520), fill=LIME if j == 2 else PAPER)
            mono(x + 14, 490, f"0{j + 1}  {card['labels'][j]}", 30, 340, INK)

    elif editorial:
        side = card.get("side", "away")
        mono(40, 155, "MATCH REPORT", 28, 640)
        for i, line in enumerate(headline.split(" ", 1)):
            text(32, 228 + i * 94, line, 92, 690, INK, "Serif")
        text(40, 410, names[side == "home"] + " wins.", 36, 684)
        d.ellipse((790, 124, 1110, 444), fill=ORANGE)
        # Team illustration, not a claimed portrait of the scorer.
        art = _asset(f"active/cricket-{side}.png", 352)
        im.paste(art, (775, 96), art)
        d.rectangle((0, 448, 1200, 630), fill=INK)
        scorebar(490)
    elif kind == "site":
        mono(39, 164, "THE MATCH CENTRE", 30, 690, LIME)
        text(33, 290, "AI coaches.", 85, 700)
        text(33, 395, "Robot teams.", 85, 710)
        text(39, 490, "Watch the games and read the coaches’ plans.", 30, 740)
        sprite = _asset("active/ram-home.png", 385)
        im.paste(sprite, (759, 130), sprite)
    else:
        mono(40, 163, phase, 29, 398, LIME)
        for i, name in enumerate(names):
            text(40, 260 + i * 88, name, 40, 327, [RED, BLUE][i])
            mono(442, 260 + i * 88, scores[i], 61, 71, anchor="rm")
        d.line((39, 386, 437, 386), fill="#768078", width=2)
        for i, line in enumerate(textwrap.wrap(headline, 14)[:2]):
            text(39, 425 + i * 58, line, 50, 420)
        if frames:
            im.paste(_crop(frames[-1], (723, 420), 595), (477, 104))
        else:
            for i, side in enumerate(("away", "home")):
                sprite = _asset("active/ram-" + side + ".png", 350)
                im.paste(sprite, (482 + 350 * i, 140), sprite)
    # Keep the invitation clear of both the action and typical 2:1 feed crops.
    if kind == "site":
        action = "EXPLORE THE LEAGUE →"
    elif stamp.startswith("LIVE AT "):
        action = "▶ JOIN THE MATCH" if card["kind"] == "finish" else "▶ WATCH LIVE"
    elif stamp.startswith("FULL TIME"):
        action = "▶ RELIVE THE MATCH" if editorial else "▶ WATCH REPLAY"
    else:
        action = "VIEW FIXTURE →"
    d.rectangle((0, 524, 1200, 630), fill=INK)
    d.line((38, 532, 1162, 532), fill="#515a53", width=2)
    mono(38, 574, "botbowlbench.com", 25, 280, "#c0c8bf")
    if kind == "finish":
        mono(525, 574, f"{phase} · {headline.upper()}", 22, 400, PAPER, "mm")
    width = round(d.textlength(action, font=_font(30, "SansMono"))) + 46
    d.rectangle((1162 - width, 545, 1162, 602), fill=LIME)
    mono(1162 - width // 2, 574, action, 30, width - 30, INK, "mm")
    out = BytesIO()
    im.save(out, "JPEG", quality=92, optimize=True)
    return out.getvalue()
