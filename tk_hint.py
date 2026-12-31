"""「ⓘ」 for the classic (tkinter) windows: an explanation stays out of sight until its button is pressed.

Mouse, Space or Enter shows the text; pressing again puts it away.  The button looks pressed while the text is shown.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any


class HintButton(ttk.Checkbutton):
    """``text`` appears in ``area`` where ``grid`` or ``pack`` (the options of that call) puts it."""

    def __init__(self, parent: tk.Misc, text: str, *, area: tk.Misc, wraplength: int = 720,
                 grid: dict[str, Any] | None = None, pack: dict[str, Any] | None = None) -> None:
        self.shown = tk.BooleanVar(master=parent, value=False)
        super().__init__(parent, text="ⓘ", style="Toolbutton", variable=self.shown, command=self._apply, takefocus=True)
        self.label = ttk.Label(area, text=text, wraplength=wraplength, justify="left")
        self._show = (lambda: self.label.grid(**grid)) if grid is not None else (lambda: self.label.pack(**(pack or {})))
        self._hide = self.label.grid_remove if grid is not None else self.label.pack_forget
        self.bind("<Return>", lambda _event: self.invoke())

    def _apply(self) -> None:
        self._show() if self.shown.get() else self._hide()


def titled_frame(parent: tk.Misc, title: str, text: str, *, grid: dict[str, Any], **options: Any) -> ttk.LabelFrame:
    """A framed group whose title carries the ⓘ; the text opens inside the frame, at ``grid``."""
    frame = ttk.LabelFrame(parent, **options)
    head = ttk.Frame(frame)
    ttk.Label(head, text=title).pack(side="left")
    HintButton(head, text, area=frame, grid=grid).pack(side="left", padx=(4, 0))
    frame.configure(labelwidget=head)
    return frame
