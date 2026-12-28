"""Where the cut goes in a landscape picture: on the black beside a film first, and steadily so."""

from __future__ import annotations

import time

import av
import pytest

from couchloom_media.mirror_video import Placement, edges, sides

WIDTH, HEIGHT = 1280, 570
CUT = sides(WIDTH, HEIGHT, 16 / 9)  # 134 on each side when it is centred
# A 16:9 film in a player that keeps clear of the camera, as a physical phone sent it (178 + 87 black).
FILM, TURNED = (178, 87), (87, 178)
CENTRED = (133, 133)


def picture(left=0, right=0, *, shade=120, bar=16, size=(WIDTH, HEIGHT), rows=None):
    """Content of one shade between black bars. ``rows(row)`` gives (left, right, shade) of a row."""
    width, height = size
    frame = av.VideoFrame(width, height, "yuv420p")
    luma = frame.planes[0]

    def row(left, right, shade):
        line = bytes([bar]) * left + bytes([shade]) * (width - left - right) + bytes([bar]) * right
        return line.ljust(luma.line_size, b"\0")

    if rows is None:
        luma.update(row(left, right, shade) * height)
    else:
        luma.update(b"".join(row(*rows(n)) for n in range(height)))
    return frame


class Mirror:
    """Shows pictures at 25 a second and notes where the cut went."""

    def __init__(self, cut=CUT):
        self.placement, self.cut, self.now = Placement(), cut, 100.0

    def show(self, frame, seconds=0.04, cut=None):
        """The places the cut had, each once, in turn."""
        places = []
        for _ in range(round(seconds * 25)):
            self.now += 0.04
            place = self.placement.left(frame, self.cut if cut is None else cut, self.now)
            if not places or places[-1] != place:
                places.append(place)
        return places


def content_lost(frame_bars, left):
    """Columns of content cut off, and of black still shown, at the left and at the right."""
    ends = left, 2 * CUT - left
    pairs = list(zip(ends, frame_bars, strict=True))
    return [max(0, end - bar) for end, bar in pairs], [max(0, bar - end) for end, bar in pairs]


@pytest.mark.parametrize("bars", [FILM, TURNED, CENTRED, (45, 0), (0, 45), (268, 0), (0, 268), (200, 20)])
def test_the_cut_takes_the_black_first(bars):
    mirror = Mirror()
    places = mirror.show(picture(*bars), 4)
    assert places[0] == CUT and len(places) <= 2  # centred until it is sure, then one move
    assert places[-1] % 2 == 0 and 0 <= places[-1] <= 2 * CUT
    lost, black = content_lost(bars, places[-1])
    # Never content on one side while there is black on the other (but for rounding).
    assert min(max(lost), max(black)) <= 2
    if sum(bars) >= 2 * CUT - 4:
        assert max(lost) <= 2 and max(black) <= 2  # a 16:9 film: all of it, and nothing else


def test_a_film_narrower_than_the_screen_is_in_its_middle():
    [_, place] = Mirror().show(picture(305, 215), 4)  # 4:3
    assert abs((305 - place) - (215 - (2 * CUT - place))) <= 2
    far = Mirror().show(picture(380, 0), 4)
    assert far[-1] == 2 * CUT  # as far as there is something to cut


def test_without_bars_the_cut_stays_in_the_middle():
    assert Mirror().show(picture(), 10) == [CUT]
    assert Mirror().show(picture(3, 5), 10) == [CUT]  # a line of black at the edge is no bar


def silhouette(row):
    """A dark scene without bars: its light parts begin somewhere else in every row."""
    return 100 + row * 7 % 260, 60 + row * 11 % 200, 90


DARK = {
    "all black": picture(shade=16),
    "nearly black": picture(150, 40, shade=30),  # no light part to end a bar
    "a silhouette": picture(rows=silhouette),
    "dim, not black": picture(150, 40, bar=34),  # a bar is black: this is a wall in the dark
    "a light in a corner": picture(rows=lambda row: (200, 40, 120) if row < 150 else (0, 0, 20)),
    "a face in the middle": picture(480, 480),  # more black than any bar
}


@pytest.mark.parametrize("scene", DARK.values(), ids=DARK)
def test_a_dark_scene_without_bars_moves_nothing(scene):
    mirror = Mirror()
    assert mirror.show(picture(), 1) == [CUT]
    assert mirror.show(scene, 60) == [CUT]


IN_A_FILM = {
    "all black": DARK["all black"],
    "a face in the middle": DARK["a face in the middle"],
    "a silhouette": picture(rows=lambda row: (400 + row * 7 % 300, 200 + row * 11 % 100, 90)),
    "a dim shot": picture(*FILM, shade=32),
}


@pytest.mark.parametrize("scene", IN_A_FILM.values(), ids=IN_A_FILM)
def test_a_dark_scene_of_a_film_with_bars_moves_nothing(scene):
    mirror = Mirror()
    [*_, place] = mirror.show(picture(*FILM), 4)
    assert mirror.show(scene, 60) == [place]


def test_a_straight_dark_edge_in_a_film_with_bars_has_to_stay_long():
    """A door in the dark looks like a wider bar. A film of another shape does too, and stays."""
    mirror = Mirror()
    [*_, place] = mirror.show(picture(*FILM), 4)
    for _ in range(5):
        assert mirror.show(picture(320, 87), 9) == [place]
        assert mirror.show(picture(*FILM), 1) == [place]
    assert mirror.show(picture(320, 87), 12)[-1] > place


def test_bars_that_come_and_go():
    mirror = Mirror()
    mirror.show(picture(), 1)
    assert mirror.show(picture(*FILM), 1.8) == [CUT]  # not yet
    [before, place] = mirror.show(picture(*FILM), 1)
    assert before == CUT and abs(place - 179) <= 2
    assert mirror.show(picture(), 1.8) == [place]
    assert mirror.show(picture(), 1) == [place, CUT]
    for _ in range(20):  # flashing: never steady
        assert mirror.show(picture(*FILM), 1) == [CUT] == mirror.show(picture(), 1)


def test_controls_over_the_film_and_uneven_edges_do_not_move_it():
    mirror = Mirror()
    [*_, place] = mirror.show(picture(*FILM), 4)
    controls = picture(rows=lambda row: (20, 20, 200) if row % 100 < 25 else (*FILM, 120))
    assert mirror.show(controls, 30) == [place]
    for wobble in (-3, 2, -1, 3, 0) * 20:  # what a codec does to an edge
        assert mirror.show(picture(FILM[0] + wobble, FILM[1] - wobble), 0.2) == [place]


def test_something_else_where_the_bars_were_brings_the_cut_back():
    """An app without a straight edge: that its content is under the cut is reason enough, later."""
    mirror = Mirror()
    [*_, place] = mirror.show(picture(*FILM), 4)
    app = picture(rows=lambda row: (30 + row * 7 % 300, 30 + row * 11 % 300, 200))
    assert mirror.show(app, 9) == [place]
    assert mirror.show(app, 3) == [place, CUT]
    assert mirror.show(app, 30) == [CUT]


def test_a_still_picture_needs_a_few_repeats():
    """A paused film comes once a second."""
    placement = Placement()
    places = [placement.left(picture(*FILM), CUT, 100.0 + second) for second in range(6)]
    assert places[:3] == [CUT] * 3 and abs(places[-1] - 179) <= 2


@pytest.mark.parametrize(("apart", "count"), [(0.04, 51), (0.3, 8), (0.7, 4), (1.5, 4), (5.0, 4), (60.0, 4)])
def test_late_pictures_do_not_put_the_move_off(apart, count):
    """On a busy television, or from a slow phone: the fourth picture is enough, whenever it comes."""
    placement, film = Placement(), picture(*FILM)
    places = [placement.left(film, CUT, 100.0 + n * apart) for n in range(60)]
    first = next(n for n, place in enumerate(places, start=1) if place != CUT)
    assert abs(first - count) <= (5 if apart < Placement.EVERY else 0)
    assert len(set(places[first - 1 :])) == 1


@pytest.mark.parametrize(
    ("size", "cut"), [((640, 284), 68), ((1920, 854), 200)], ids=["a slower link", "a faster one"]
)
def test_another_size_starts_in_the_middle_again(size, cut):
    mirror = Mirror()
    mirror.show(picture(*FILM), 4)
    bars = [round(bar * size[0] / WIDTH) for bar in FILM]
    [first, then] = mirror.show(picture(*bars, size=size), 4, cut=cut)
    assert first == cut and abs(then - (cut + (bars[0] - bars[1]) / 2)) <= 2


def test_a_turned_phone_starts_in_the_middle_again():
    mirror = Mirror()
    [*_, place] = mirror.show(picture(*FILM), 4)
    assert place != CUT
    assert mirror.show(picture(size=(HEIGHT, WIDTH)), 1, cut=0) == [0]
    assert mirror.show(picture(*FILM), 0.04) == [CUT]


def test_from_one_landscape_to_the_other():
    """Turned half round at once: the same size, so only the bars tell."""
    mirror = Mirror()
    [*_, place] = mirror.show(picture(*FILM), 4)
    [still, other] = mirror.show(picture(*TURNED), 4)
    assert still == place and abs(other - 88) <= 2


@pytest.mark.parametrize("size", [(320, 142), (640, 284), (1280, 570), (1920, 854)])
def test_edges_at_every_size(size):
    width = size[0]
    bars = [round(bar * width / WIDTH) for bar in FILM]
    seen = edges(picture(*bars, size=size))
    assert (seen.left, seen.right) == tuple(bars) == (seen.black_left, seen.black_right)


def test_looking_costs_next_to_nothing():
    """Five looks a second, each far below a millisecond: the bound leaves room for a busy machine."""
    frame = picture(*FILM, size=(1920, 854))
    began = time.perf_counter()
    for _ in range(100):
        edges(frame)
    assert (time.perf_counter() - began) / 100 < 0.005
    mirror = Mirror()
    looks = []
    mirror.placement.look = lambda *_args: looks.append(1)
    mirror.show(frame, 4)
    assert len(looks) <= 21
