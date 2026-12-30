from io import BytesIO

from PIL import Image

from bench.card_art import render


def test_card_footer(monkeypatch):
    from PIL import ImageDraw

    original = ImageDraw.ImageDraw.text
    labels = []

    def record(draw, xy, label, *args, **kwargs):
        labels.append(label)
        return original(draw, xy, label, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    for kind, stamp, action in [
        ("site", "", "EXPLORE THE LEAGUE →"),
        ("scoreboard", "UP NEXT", "VIEW FIXTURE →"),
        ("scoreboard", "LIVE AT 10:26 UTC / 30 DEC", "▶ WATCH LIVE"),
        ("finish", "LIVE AT 10:26 UTC / 30 DEC", "▶ JOIN THE MATCH"),
        ("finish", "FULL TIME / 30 DEC", "▶ WATCH REPLAY"),
        ("report", "FULL TIME", "▶ RELIVE THE MATCH"),
        ("scoreboard", "CANCELLED", "VIEW FIXTURE →"),
    ]:
        labels.clear()
        image = Image.open(BytesIO(render(dict(kind=kind, stamp=stamp), [])))
        assert "botbowlbench.com" in labels and action in labels
        assert min(image.getpixel((1145, 555))[:2]) > 200


def test_render_dimensions_and_jpeg_for_card_kinds():
    for kind in ("scoreboard", "finish", "report", "site"):
        data = render(
            {
                "kind": kind,
                "away_name": "Very Long Away Team Name",
                "home_name": "Home",
                "away_score": 2,
                "home_score": 1,
                "stamp": "LIVE AT 10:26 UTC / 30 DEC",
                "phase": "HALF 2 / TURN 3",
                "headline": "A narrow finish at the line",
                "labels": ["BLOCK", "OPEN FIELD", "TOUCHDOWN"],
            },
            [],
        )
        image = Image.open(BytesIO(data))
        assert image.size == (1200, 630)
        assert image.format == "JPEG"


def test_frames_can_render_real_positions_and_report_panels():
    def frame(x, y):
        return {
            "state": {
                "pitch": {"balls": [{"position": {"x": x, "y": y}}]},
                "away_team": {
                    "players_by_id": {"a": {"role": "Blitzer", "position": {"x": x, "y": y}, "state": {"up": True}}}
                },
                "home_team": {
                    "players_by_id": {"h": {"role": "Lineman", "position": {"x": 6, "y": 5}, "state": {"up": True}}}
                },
            }
        }

    frames = [frame(2, 3), frame(4, 4), frame(7, 6)]
    image = Image.open(
        BytesIO(
            render(
                {
                    "kind": "finish",
                    "away_name": "Away",
                    "home_name": "Home",
                    "away_score": 1,
                    "home_score": 0,
                    "headline": "Touchdown",
                    "labels": ["BLOCK", "GAP", "SCORE"],
                },
                frames,
            )
        )
    )
    assert image.size == (1200, 630)
    assert len(image.getcolors(maxcolors=1200 * 630)) > 100
    assert max(image.getpixel((10, 10))) < 60
    assert min(image.getpixel((820, 510))[:2]) > 200
