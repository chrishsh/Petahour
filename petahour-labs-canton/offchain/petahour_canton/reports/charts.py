"""matplotlib charts for the notebook (BUILD_SPEC d.1 ``reports/charts.py``).

Every function takes plain data (a ``ScenarioResult``'s tables or a ``World``) and returns a
``matplotlib.figure.Figure``; nothing is shown or saved unless the caller asks (``save(fig, path)``).
The ``Agg`` backend is selected on import when no backend is active, so the module works headless
in pytest and in CI.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

import matplotlib

if matplotlib.get_backend().lower() not in ("agg", "module://matplotlib_inline.backend_inline"):
    try:
        matplotlib.use("Agg")
    except Exception:  # pragma: no cover - a notebook backend is already live
        pass

import matplotlib.pyplot as plt  # noqa: E402

PALETTE = ("#3b6ea8", "#c8553d", "#7a9e3b", "#8e6bb0", "#d19a2a", "#4a9c9c")


def _ax(title: str, figsize=(6.4, 3.6)):
    fig, ax = plt.subplots(figsize=figsize)
    ax.set_title(title, fontsize=11)
    ax.spines[["top", "right"]].set_visible(False)
    return fig, ax


def _f(series):
    """Decimal / text columns -> floats for plotting."""
    return [float(x) for x in series]


def model_cases_bar(df) -> "plt.Figure":
    """s09 ``cases``: first-loss return per model case (bps): simulator, reference, closed form."""
    fig, ax = _ax("First-loss return by model case")
    x = list(range(len(df)))
    for i, (col, label) in enumerate((("returnBps", "simulator"), ("referenceBps", "reference"),
                                      ("closedFormBps", "closed form"))):
        ax.bar([j + (i - 1) * 0.27 for j in x], _f(df[col]), width=0.27, label=label, color=PALETTE[i])
    ax.set_xticks(x, list(df["case"]))
    ax.set_ylabel("bps a year")
    ax.legend(frameon=False, fontsize=8)
    return fig


def licence_line(df) -> "plt.Figure":
    """s08 ``licence``: the licence accrued day by day (10 bp a year of the average loan)."""
    fig, ax = _ax("Data licence accrual")
    ax.plot(_f(df["day"]), _f(df["licence"]), color=PALETTE[2])
    ax.set_xlabel("day")
    ax.set_ylabel("US$ accrued")
    return fig


def privacy_heatmap(matrix) -> "plt.Figure":
    """s14 ``matrix``: active contracts per party and template (what each party's node stores)."""
    import numpy as np

    data = matrix.astype(float).values
    fig, ax = plt.subplots(figsize=(1.6 + 0.9 * data.shape[1], 0.9 + 0.4 * data.shape[0]))
    ax.imshow(data > 0, cmap="Blues", vmin=0, vmax=1.4, aspect="auto")
    for (i, j), val in np.ndenumerate(data):
        ax.text(j, i, f"{int(val)}", ha="center", va="center", fontsize=8)
    ax.set_xticks(np.arange(data.shape[1]), matrix.columns, rotation=30, ha="right", fontsize=8)
    ax.set_yticks(np.arange(data.shape[0]), matrix.index, fontsize=8)
    ax.set_title("Sub-transaction privacy: who stores what", fontsize=11)
    return fig


def crash_chart(df) -> "plt.Figure":
    """s11 ``crash_table``: the pool's loss and the seniors' change against the TCPI fall."""
    fig, ax = _ax("Crash table: loss and senior change by TCPI fall")
    x = [100 * v for v in _f(df["fall"])]
    ax.plot(x, [100 * v for v in _f(df["lossFrac"])], marker="o", label="loss (% of loans)", color=PALETTE[1])
    ax.plot(x, [100 * v for v in _f(df["seniorChange"])], marker="o", label="seniors' change (%)", color=PALETTE[0])
    ax.axhline(0, color="#999", lw=0.8)
    ax.set_xlabel("TCPI fall (%)")
    ax.set_ylabel("%")
    ax.legend(frameon=False, fontsize=8)
    return fig


def batch_bytes(model, measured=None) -> "plt.Figure":
    """ADR 9.2 batch model band (F + B x v) with the simulator's measured batches on top."""
    fig, ax = _ax("Batch_Apply bytes against batch size")
    ax.fill_between(model["items"], model["kb_low"], model["kb_high"], alpha=0.25, color=PALETTE[0],
                    label="ADR 9.2 model (v = 6 to 15 KB)")
    if measured is not None and len(measured):
        ax.scatter(measured["items"], measured["bytes"] / 1000, color=PALETTE[1], s=18, label="simulator")
    ax.set_xlabel("items in the batch")
    ax.set_ylabel("KB")
    ax.legend(frameon=False, fontsize=8)
    return fig


def latency(df) -> "plt.Figure":
    """s13 ``latency``: modelled confirmation latency (ms) by sequencer group size N."""
    fig, ax = _ax("Confirmation latency by sequencer group size")
    ax.bar([str(n) for n in df["N"]], _f(df["latencyMs"]), color=PALETTE[3])
    ax.set_xlabel("sequencers (N)")
    ax.set_ylabel("ms")
    return fig


def save(fig, path, dpi: int = 120) -> Path:
    """Write ``fig`` to ``path`` (PNG/SVG by suffix) and close it."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(p, dpi=dpi, bbox_inches="tight")
    plt.close(fig)
    return p


def close_all() -> None:
    """Free every open figure (long test runs)."""
    plt.close("all")
