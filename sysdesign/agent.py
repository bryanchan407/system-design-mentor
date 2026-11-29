"""The agent loop, provider-neutral: model turn, run tool calls, feed results back, repeat.

It never prints: everything goes through `emit(event_dict)`, so the same loop drives
the terminal CLI and the desktop app. Event types:
  {"type": "thinking"}                                   a model call started
  {"type": "message", "role": "mentor", "text": ...}     mentor text
  {"type": "tool", "name", "args", "output", "is_error"} a tool call finished
  {"type": "notice", "text": ...}                        harness notice (blocked, cut off, cancelled...)
"""

import threading
from typing import Callable

from .model import ToolCall
from .prompts import briefing
from .state import decision_filename
from .tools import Toolbox

MAX_STEPS = 30  # tool rounds per learner message, a runaway guard


class TurnCancelled(Exception):
    pass


class Tutor:
    def __init__(self, chat, toolbox: Toolbox, emit: Callable[[dict], None]):
        self.chat = chat  # anything with add_user_text / step / add_tool_results / snapshot / restore
        self.toolbox = toolbox
        self.emit = emit
        self.cancel_requested = threading.Event()
        self._briefed = False

    def send(self, user_text: str) -> None:
        """Handle one learner message. On cancel, Ctrl-C or an API error the whole turn is rolled
        back, so the history never holds a function call without its response."""
        snap, briefed = self.chat.snapshot(), self._briefed
        self.cancel_requested.clear()
        try:
            self._send(user_text)
        except BaseException:
            self.chat.restore(snap)
            self._briefed = briefed
            raise

    def _check_cancel(self) -> None:
        if self.cancel_requested.is_set():
            raise TurnCancelled()

    def _send(self, user_text: str) -> None:
        if not self._briefed:
            prog = self.toolbox.store.progress
            i = prog.current_index if prog.phase == "working" else None
            path = decision_filename(i, prog.agenda[i].principle_id) if i is not None else None
            user_text = briefing(prog, decision_path=path, session_start=True) + "\n\nLearner: " + user_text
            self._briefed = True
        self.chat.add_user_text(user_text)

        for _ in range(MAX_STEPS):
            self._check_cancel()
            self.emit({"type": "thinking"})
            turn = self.chat.step()
            self._check_cancel()
            if turn.text.strip():
                self.emit({"type": "message", "role": "mentor", "text": turn.text.strip()})
            if turn.blocked:
                self.emit({"type": "notice", "text": f"No response from the model ({turn.finish_reason})."})
                return
            if not turn.tool_calls:
                if turn.finish_reason == "MAX_TOKENS":
                    self.emit({"type": "notice", "text": "The response was cut off."})
                return

            results: list[tuple[ToolCall, str, bool]] = []
            for call in turn.tool_calls:
                out, is_err = self.toolbox.run(call.name, call.args)
                self.emit({"type": "tool", "name": call.name, "args": call.args, "output": out, "is_error": is_err})
                results.append((call, out, is_err))
            self.chat.add_tool_results(results)

        self.emit({"type": "notice", "text": f"Stopped after {MAX_STEPS} tool rounds."})
