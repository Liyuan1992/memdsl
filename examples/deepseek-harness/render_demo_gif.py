"""Render the verified fictional-workspace interoperability transcript as a GIF."""

from __future__ import annotations

import os
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 960, 540
BACKGROUND = "#071018"
PANEL = "#101c27"
TEXT = "#d8e6f3"
MUTED = "#7f93a6"
GREEN = "#45d483"
BLUE = "#5db7ff"
ORANGE = "#ffb454"

SCENES = [
    (
        "memdsl + DeepSeek Harness",
        [
            "Declarative memory with explicit review gates",
            "Official Harness MCP bridge / stdio",
            "Fictional Alex workspace - safe to publish",
        ],
        3500,
        BLUE,
    ),
    (
        "Install the public release",
        [
            "$ pip install \"memdsl[mcp]==0.9.1\"",
            "Successfully installed memdsl-0.9.1",
            "$ dsh --version",
            "0.1.1-rc.2",
        ],
        5000,
        GREEN,
    ),
    (
        "Compose the Harness overlay",
        [
            "$ dsh web --patch memdsl.cordis.yml --dump-config",
            "- id: memory-memdsl",
            "  name: '@deepseek-ai/dsh-mcp-client'",
            "  serverName: memdsl",
            "  command: memdsl-mcp",
            "  scopes: read:summary,read:search",
        ],
        6500,
        BLUE,
    ),
    (
        "Query the real MCP stdio server",
        [
            "$ python examples/deepseek-harness/demo.py",
            "tools_count: 11",
            "query_status: ok",
            "MUST: boundary:privacy.no_family_in_public",
            "MUST: boundary:schedule.no_meetings_before_10",
        ],
        7500,
        GREEN,
    ),
    (
        "The default overlay cannot write",
        [
            "memory_propose -> denied: true",
            "configured: read:summary, read:search",
            "missing: write:candidate",
            "A visible tool is not an authorization grant.",
        ],
        6500,
        ORANGE,
    ),
    (
        "Authority remains review-gated",
        [
            "Source declarations are normative authority.",
            "Pending proposals are not queryable durable memory.",
            "Human approval remains explicit.",
            "github.com/Liyuan1992/memdsl",
        ],
        5500,
        ORANGE,
    ),
]


def _font(size: int, *, bold: bool = False):
    names = ["CascadiaMono.ttf", "consolab.ttf" if bold else "consola.ttf", "DejaVuSansMono.ttf"]
    for name in names:
        windows = os.environ.get("WINDIR")
        candidate = Path(windows) / "Fonts" / name if windows else Path(name)
        try:
            return ImageFont.truetype(str(candidate if candidate.exists() else name), size)
        except OSError:
            continue
    return ImageFont.load_default()


def _frame(index: int, title: str, lines: list[str], accent: str) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((38, 32, WIDTH - 38, HEIGHT - 32), radius=18, fill=PANEL, outline="#243747", width=2)
    draw.ellipse((62, 56, 76, 70), fill="#ff5f57")
    draw.ellipse((84, 56, 98, 70), fill="#febc2e")
    draw.ellipse((106, 56, 120, 70), fill="#28c840")
    draw.text((142, 51), "DeepSeek Harness interoperability demo", font=_font(17), fill=MUTED)
    draw.text((68, 105), title, font=_font(27, bold=True), fill=accent)
    y = 160
    for source in lines:
        color = GREEN if source.startswith("$") else TEXT
        for line in textwrap.wrap(source, width=82, subsequent_indent="  ") or [""]:
            draw.text((72, y), line, font=_font(19), fill=color)
            y += 31
        y += 4
    draw.text((68, HEIGHT - 68), "Actual package + stdio output; fictional data only", font=_font(15), fill=MUTED)
    progress_left = 610
    progress_width = 270
    draw.rounded_rectangle((progress_left, HEIGHT - 65, progress_left + progress_width, HEIGHT - 55), radius=5, fill="#243747")
    fill = int(progress_width * (index + 1) / len(SCENES))
    draw.rounded_rectangle((progress_left, HEIGHT - 65, progress_left + fill, HEIGHT - 55), radius=5, fill=accent)
    return image


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    output = root / "docs" / "assets" / "deepseek-harness-demo.gif"
    output.parent.mkdir(parents=True, exist_ok=True)
    frames = [_frame(i, title, lines, accent) for i, (title, lines, _, accent) in enumerate(SCENES)]
    durations = [duration for _, _, duration, _ in SCENES]
    frames[0].save(
        output,
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
        optimize=True,
        disposal=2,
    )
    print(f"rendered {output.name}: {sum(durations) / 1000:.1f}s, {len(frames)} frames")


if __name__ == "__main__":
    main()
