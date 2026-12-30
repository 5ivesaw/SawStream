"""Keyboard and mouse dialogs shared by both deck layouts."""

from textual.app import ComposeResult
from textual.containers import Vertical, Horizontal
from textual.screen import ModalScreen
from textual.widgets import Button, Static


class Dialog(ModalScreen[bool]):
    DEFAULT_CSS = """
    Dialog { align: center middle; background: #000000 65%; }
    Dialog Vertical { width: 64; max-width: 96%; height: auto; max-height: 96%;
        overflow-y: auto; padding: 1 2; border: round #d0f64b; background: #0e1317; }
    Dialog .heading { color: #d0f64b; text-style: bold; margin-bottom: 1; }
    Dialog Horizontal { height: 3; margin-top: 1; align-horizontal: right; }
    """
    BINDINGS = [("escape", "close", "Close"), ("question_mark", "close", "Close")]

    def __init__(self, title, body, confirm=None):
        super().__init__()
        self.heading, self.body, self.confirm = title, body, confirm

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.heading, classes="heading", markup=False)
            yield Static(self.body, markup=False)
            with Horizontal():
                yield Button("Cancel" if self.confirm else "Close", id="close")
                if self.confirm:
                    yield Button(self.confirm, id="confirm", variant="error")

    def action_close(self):
        self.dismiss(False)

    def on_button_pressed(self, event):
        event.stop()
        self.dismiss(event.button.id == "confirm")


HELP = """NAVIGATION
1–8       Switch tabs       /       Search or filter
v         Compact deck      Esc     Leave input
F1        Jump to playing   q       Quit
Shift+Enter   Play from the selected home track

QUEUE   ·   Focus the track list to edit
Shift ↑ ↓ Move selection    Enter   Play selection
Ctrl+S    Save queue        Ctrl+O  Restore queue
z         Shuffle           r       Repeat mode

PLAYBACK
Space     Pause / resume    n / p   Next / previous
[ / ]     Seek 10 seconds   - / =   Volume
a         My Radio          m       Mute
f         Favorites / like          s       Save streams
, / .     Lyrics timing     b / c   Visualizer / color"""
