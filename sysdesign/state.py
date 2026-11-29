"""Learner progress, persisted in <project>/.sysdesign/progress.json.

This is the harness's long-term memory: conversation history is discarded
between sessions, but the app profile, agenda, gate results and notes survive.
"""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class AgendaItem:
    principle_id: str
    why: str  # why this principle matters for THIS app
    decision_passed: bool = False
    check_passed: bool = False
    done: bool = False
    grader_feedback: str = ""
    summary: str = ""  # filled in on completion


@dataclass
class Progress:
    app: dict | None = None  # {"name", "pitch", "core_features", "scale_assumptions"}
    agenda: list[AgendaItem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # learner's answers to structured questions: {principle_id, question, kind, options, answer, confidence, reasoning}
    answers: list[dict] = field(default_factory=list)
    scratch: dict = field(default_factory=dict)  # data multi-step checks keep between runs

    @property
    def current_index(self) -> int | None:
        return next((i for i, a in enumerate(self.agenda) if not a.done), None)

    @property
    def current(self) -> AgendaItem | None:
        i = self.current_index
        return self.agenda[i] if i is not None else None

    @property
    def phase(self) -> str:
        if not self.app or not self.agenda:
            return "intake"
        return "working" if self.current else "finished"


class Store:
    def __init__(self, project_dir: Path):
        self.path = project_dir / ".sysdesign" / "progress.json"
        self.progress = self._load()

    def _load(self) -> Progress:
        if not self.path.exists():
            return Progress()
        data = json.loads(self.path.read_text())
        data["agenda"] = [AgendaItem(**a) for a in data.get("agenda", [])]
        return Progress(**{k: v for k, v in data.items() if k in Progress.__dataclass_fields__})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(asdict(self.progress), indent=2))


def decision_filename(index: int, principle_id: str) -> str:
    return f"decisions/{index:02d}-{principle_id}.md"
