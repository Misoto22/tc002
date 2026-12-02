"""Plan limits of Claude Code, Codex and Gemini, two agents a page, one 8-pixel row each.

Layout of a row (52 px wide):
  x 1-5    agent mark, 5x5, in the agent's colour
  x 8-18   5-hour % used, small font; amber from 80 %, blinking from 95 %
  x 25-50  5-hour bar, 3 px tall; under it a 1 px line for the 7-day %
When an agent reports no 5-hour figure (Claude Code on some plans), the number and the
bar show its 7-day % instead and the thin line stays empty; "--" only when neither is known.
Claude Code is always shown; Codex and Gemini when this Mac has them (Codex keeps its row
when it is the only other one, so the screen never shows a single agent). Two rows fit:
with three agents the screen shows Claude Code and Codex, then Gemini. Each page fills its
bars from empty, then holds. The `agents` option keeps one pair on screen instead
("claude+gemini": Claude Code and Gemini only, never paging).
"""

from dataclasses import dataclass
from typing import ClassVar

from ..render.anim import Animation
from ..render.canvas import Canvas
from ..render.palette import LED
from ..usage.claude import ClaudeUsage
from ..usage.codex import CodexUsage
from ..usage.gemini import GeminiUsage

FILL_FRAMES, FILL_MS, HOLD_MS, BLINK_MS = 12, 40, 4000, 500
WARN, CRITICAL = 80, 95
BAR_X, BAR_W = 25, 26
AGENTS = {
    "claude": (LED["orange"], ["#.#.#", ".###.", "#####", ".###.", "#.#.#"]),
    "codex": (LED["teal"], [".###.", "#...#", "#.#.#", "#...#", ".###."]),
    "gemini": (LED["blue"], ["..#..", "..#..", "##.##", "..#..", "..#.."]),
}
ROW_Y = (1, 9)


@dataclass(frozen=True)
class Row:
    agent: str
    five_hour: int | None  # % used, rounded; None when the agent has not reported it
    week: int | None


@dataclass(frozen=True)
class State:
    rows: tuple[Row, ...]


def _round(pct):
    return None if pct is None else max(0, min(100, round(pct)))


def _bar(c, y, height, pct, colour):
    c.rect(BAR_X, y, BAR_W, height, LED["track"])
    if pct:
        c.rect(BAR_X, y, max(1, round(BAR_W * pct / 100)), height, colour)


def headline(row):
    """The % the row leads with: the 5-hour figure, or the 7-day one when there is none."""
    return row.five_hour if row.five_hour is not None else row.week


def draw_row(c, row, y, progress=1.0, lit=True):
    colour, mark = AGENTS[row.agent]
    main = headline(row)
    known = main is not None
    c.sprite(1, y, mark, colour if known else LED["gray"])
    if not known:
        c.text(8, y, "--", LED["gray"], big=False)
    elif lit:
        warn = main >= WARN
        c.text(8, y, f"{main}%", LED["amber"] if warn else LED["white"], big=False)
    eased = 1 - (1 - progress) ** 3
    _bar(c, y, 3, (main or 0) * eased, colour)
    under = row.week if row.five_hour is not None else 0  # already the bar above
    _bar(c, y + 4, 1, (under or 0) * eased, LED["soft_white"])


def pages(state):
    """The rows two at a time, as they fit on the screen."""
    return [state.rows[i : i + len(ROW_Y)] for i in range(0, len(state.rows), len(ROW_Y))]


def frame(rows, progress=1.0, lit=True):
    c = Canvas()
    for row, y in zip(rows, ROW_Y, strict=False):
        draw_row(c, row, y, progress, lit)
    return c


def _page(rows, blinks):
    frames = [frame(rows, i / FILL_FRAMES) for i in range(1, FILL_FRAMES + 1)]
    delays = [FILL_MS] * (FILL_FRAMES - 1) + [HOLD_MS]
    if any(headline(r) is not None and headline(r) >= CRITICAL for r in rows):
        frames += [frame(rows, lit=False), frame(rows)] * blinks
        delays += [BLINK_MS] * (2 * blinks)
    return frames, delays


def render(state):
    frames, delays = [], []
    split = len(pages(state)) > 1  # two pages must share the clock's frame budget
    for rows in pages(state):
        more, wait = _page(rows, 2 if split else 4)
        frames += more
        delays += wait
    return Animation(frames, delays, key=state)


class UsageScreen:
    """Re-renders only when a rounded percentage changes."""

    APP = "usage"
    TICK = 30.0
    # "auto": every agent this Mac has, paging when there are three; a pair: just those two
    OPTIONS: ClassVar[dict] = {
        "agents": ("choice", "auto", ("auto", "claude+gemini", "claude+codex")),
    }

    def __init__(self, claude=None, codex=None, gemini=None, options=None):
        self.claude, self.codex = claude or ClaudeUsage(), codex or CodexUsage()
        self.gemini = gemini or GeminiUsage()
        self.agents = (options or {}).get("agents", "auto")

    def sample(self):
        readers = {"claude": self.claude, "codex": self.codex, "gemini": self.gemini}
        if self.agents != "auto":
            shown = self.agents.split("+")
            read = {agent: readers[agent].collect() for agent in shown}
            rows = (Row(a, _round(read[a].limit_5h), _round(read[a].limit_week)) for a in shown)
            return State(tuple(rows))
        read = {agent: reader.collect() for agent, reader in readers.items()}
        shown = ["claude"] + [a for a in ("codex", "gemini") if read[a].source != "none"]
        if len(shown) == 1:
            shown.append("codex")  # the familiar pair, Codex marked unknown
        rows = (Row(a, _round(read[a].limit_5h), _round(read[a].limit_week)) for a in shown)
        return State(tuple(rows))

    def render(self, state):
        return render(state)
