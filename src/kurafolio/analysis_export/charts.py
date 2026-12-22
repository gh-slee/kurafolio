"""PNG charts for the ODS and PDF analysis exports."""
from __future__ import annotations

from pathlib import Path

from kurafolio.reporting import INK, TEAL, _with_render_cache

FIGURE_SIZE = (10.5, 3.4)
FIGURE_DPI = 160


def axis_limits(values) -> tuple[float, float]:
    """Horizontal limits include negative bars and keep a small margin."""
    numbers = [float(value) for value in values]
    low = min([*numbers, 0.0]) if numbers else 0.0
    high = max([*numbers, 0.0]) if numbers else 0.0
    margin = max(high - low, 1.0) * 0.05
    left = low - margin if low < 0 else 0.0
    right = high + margin if high > 0 else 0.0
    if left == right:
        right = left + 1.0
    return left, right


@_with_render_cache
def render_charts(book, directory: Path, font_path: Path) -> dict[str, Path]:
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt
    from matplotlib.font_manager import FontProperties, fontManager
    from matplotlib.ticker import FuncFormatter

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    fontManager.addfont(str(font_path))
    font_name = FontProperties(fname=str(font_path)).get_name()
    plt.rcParams.update({
        'font.family': font_name, 'font.size': 11, 'axes.unicode_minus': False,
        'axes.labelcolor': INK, 'text.color': INK, 'text.parse_math': False,
        'xtick.color': INK, 'ytick.color': INK, 'figure.facecolor': 'white',
        'axes.facecolor': 'white', 'savefig.facecolor': 'white',
        'axes.spines.top': False, 'axes.spines.right': False,
        'axes.edgecolor': '#CDD8DD',
    })
    formatter = FuncFormatter(lambda value, _: f'{value:,.0f}')

    def no_math(text):
        if hasattr(text, 'set_parse_math'):
            text.set_parse_math(False)
        return text

    paths = {}
    for chart in book.charts:
        values = [float(value) for value in chart.values]
        figure, axis = plt.subplots(figsize=FIGURE_SIZE, constrained_layout=True)
        axis.barh(list(chart.labels), values, color=TEAL, height=0.55)
        no_math(axis.set_title(chart.title, loc='left', fontsize=15, pad=16))
        no_math(axis.set_xlabel(book.currency))
        axis.set_axisbelow(True)
        axis.grid(axis='x', color='#E7EEF0', linewidth=0.8)
        axis.xaxis.set_major_formatter(formatter)
        axis.invert_yaxis()
        left, right = axis_limits(values)
        axis.set_xlim(left, right)
        for tick in [*axis.get_xticklabels(), *axis.get_yticklabels()]:
            no_math(tick)
        path = directory / f'{chart.key}.png'
        figure.savefig(path, dpi=FIGURE_DPI, bbox_inches='tight', pad_inches=0.2)
        plt.close(figure)
        paths[chart.key] = path
    return paths
