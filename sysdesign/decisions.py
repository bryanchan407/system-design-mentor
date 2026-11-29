"""The decision gate: before building anything for a principle, the learner must
write a decision record comparing real alternatives for THEIR app.

Two layers, both required to pass:
  1. Structural validation in code (cheap, deterministic): are there 2+ options, each with
     pros AND cons, a decision naming one of them, a justification, and a "revisit if"?
  2. A separate grader model call (an LLM judge, independent of the tutor's conversation)
     scores the record against the principle's rubric and returns JSON.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .catalog import Principle

DECISION_TEMPLATE = """\
# Decision: {name}

<!-- Fill in every section. Comments like this one are ignored by the checker.
     Compare REAL alternatives for YOUR app, and cite your numbers from the requirements record. -->

## Context
<!-- What problem in your app forces this decision? Which requirements/estimates matter here? -->

## Options

### Option A: <name>
**Pros:**
**Cons:**

### Option B: <name>
**Pros:**
**Cons:**

<!-- Add Option C etc. if you considered more. -->

## Decision
<!-- Which option, by name. -->

## Why this fits my app
<!-- Justify against your requirements and estimates. Why do the cons not matter (yet)? -->

## Revisit if
<!-- What change in load, features or constraints would make you choose differently? -->
"""

REQUIREMENTS_TEMPLATE = """\
# Requirements & Estimates: {app}

<!-- Comments like this one are ignored by the checker. Show your working. -->

## Functional requirements
<!-- What users can do. Be specific to your app. -->

## Non-functional requirements
<!-- Numeric targets: e.g. p99 latency, availability, throughput. -->

## Out of scope
<!-- What you are deliberately NOT building yet. -->

## Estimates
<!-- Users -> requests/day -> average and peak QPS. Read:write ratio. Bytes per record -> storage after N years. -->
"""

GRADE_SCHEMA = {
    "type": "object",
    "properties": {
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "criterion": {"type": "string"},
                    "met": {"type": "boolean"},
                    "comment": {"type": "string"},
                },
                "required": ["criterion", "met", "comment"],
            },
        },
        "specific_to_app": {
            "type": "boolean",
            "description": "True only if the reasoning is about this specific app and its numbers, not generic textbook text",
        },
        "verdict": {"type": "string", "enum": ["pass", "revise"]},
        "feedback": {"type": "string", "description": "2-4 sentences for the learner: what is strong, and what to improve. Ask, don't rewrite."},
    },
    "required": ["criteria", "specific_to_app", "verdict", "feedback"],
}

GRADER_SYSTEM = """\
You are a strict but fair system design reviewer grading a learner's written decision record.
Judge only what is written. Do not rewrite it or supply the answer. A criterion is met only if
the record addresses it concretely; vague claims ("it's scalable", "it's fast") don't count.
Generic textbook text that isn't tied to this app's requirements and numbers is not specific_to_app.
Choose "pass" only if nearly all criteria are met and the reasoning is specific to the app."""


@dataclass
class Review:
    passed: bool
    problems: list[str] = field(default_factory=list)  # structural problems (code-level)
    grade: dict | None = None  # grader JSON

    def render(self) -> str:
        if self.problems:
            return "Decision record NOT ACCEPTED (structure):\n" + "\n".join(f"  - {p}" for p in self.problems)
        g = self.grade or {}
        lines = [f"Decision record {'ACCEPTED' if self.passed else 'NEEDS REVISION'} (grader verdict: {g.get('verdict')})"]
        for c in g.get("criteria", []):
            lines.append(f"  [{'x' if c.get('met') else ' '}] {c.get('criterion')}: {c.get('comment')}")
        lines.append(f"  specific to this app: {g.get('specific_to_app')}")
        lines.append(f"Feedback: {g.get('feedback')}")
        return "\n".join(lines)


def template_for(p: Principle, app_name: str) -> str:
    if p.template == "requirements":
        return REQUIREMENTS_TEMPLATE.format(app=app_name)
    return DECISION_TEMPLATE.format(name=p.name)


def _sections(text: str, level: int) -> dict[str, str]:
    """Split markdown into {heading_lower: body} at exactly the given heading level."""
    out, current = {}, None
    prefix = "#" * level + " "
    for line in text.splitlines():
        if line.startswith(prefix) and not line.startswith(prefix + "#"):
            current = line[len(prefix):].strip()
            out[current.lower()] = ""
        elif current is not None:
            if re.match(r"^#{1,%d} " % (level - 1), line) if level > 1 else False:
                current = None  # a higher-level heading ends this section
            else:
                out[current.lower()] += line + "\n"
    return out


def _words(s: str) -> int:
    return len(re.findall(r"[A-Za-z0-9][\w'/.-]*", s))


def _find(sections: dict[str, str], key: str) -> str | None:
    return next((body for h, body in sections.items() if key in h), None)


def validate_structure(p: Principle, text: str) -> list[str]:
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    problems = []
    secs = _sections(text, 2)

    if p.template == "requirements":
        for key, label, min_words in [("functional", "Functional requirements", 20), ("non-functional", "Non-functional requirements", 10),
                                      ("out of scope", "Out of scope", 5), ("estimat", "Estimates", 25)]:
            body = next((b for h, b in secs.items() if key in h and not (key == "functional" and "non-functional" in h)), None)
            if body is None:
                problems.append(f"missing the '{label}' section")
            elif _words(body) < min_words:
                problems.append(f"'{label}' is too thin ({_words(body)} words; at least {min_words})")
        nf = next((b for h, b in secs.items() if "non-functional" in h), "")
        if nf and not re.search(r"\d", nf):
            problems.append("non-functional requirements need numeric targets (e.g. p99 < 200 ms, 99.9% availability)")
        est = _find(secs, "estimat") or ""
        if len(re.findall(r"\d[\d,.]*", est)) < 4:
            problems.append("estimates need actual numbers with working (QPS, read:write ratio, storage)")
        return problems

    options_body = _find(secs, "option")
    if options_body is None:
        return ["missing the 'Options' section"]
    options = _sections(options_body, 3)
    real = {}
    for heading, body in options.items():
        name = heading.split(":", 1)[1].strip() if ":" in heading else heading
        if not name or "<name>" in name:
            continue
        pros = re.search(r"pros:?\**\s*(.*?)(?=\**cons|\Z)", body, flags=re.S | re.I)
        cons = re.search(r"cons:?\**\s*(.*)", body, flags=re.S | re.I)
        if not pros or _words(pros.group(1)) < 4:
            problems.append(f"option '{name}' needs real pros")
        if not cons or _words(cons.group(1)) < 4:
            problems.append(f"option '{name}' needs real cons. Every option has downsides; name them")
        real[name] = body
    if len(real) < 2:
        problems.append(f"compare at least 2 named options (found {len(real)})")

    decision = _find(secs, "decision")
    if not decision or not decision.strip():
        problems.append("the 'Decision' section is empty")
    elif real and not any(name in decision.lower() or any(len(t) >= 4 and t in decision.lower() for t in re.findall(r"\w+", name))
                          for name in real):
        problems.append("the 'Decision' section should name one of your options")
    for key, label, n in [("context", "Context", 15), ("why", "Why this fits my app", 40), ("revisit", "Revisit if", 10)]:
        body = _find(secs, key)
        if body is None:
            problems.append(f"missing the '{label}' section")
        elif _words(body) < n:
            problems.append(f"'{label}' is too thin ({_words(body)} words; at least {n})")
    return problems


def review(p: Principle, record_path: Path, app: dict, requirements_text: str | None,
           grade_fn: Callable[[str, str, dict], dict]) -> Review:
    if not record_path.exists():
        return Review(False, [f"{record_path.name} not found"])
    text = record_path.read_text()
    problems = validate_structure(p, text)
    if problems:
        return Review(False, problems)  # don't spend a model call on an incomplete record

    prompt = "\n\n".join(filter(None, [
        f"APP: {app.get('name')}: {app.get('pitch')}\nCore features: {', '.join(app.get('core_features', []))}\n"
        f"Scale assumptions: {app.get('scale_assumptions')}",
        f"PRINCIPLE: {p.name}. {p.summary}",
        "RUBRIC (score each criterion):\n" + "\n".join(f"- {r}" for r in p.rubric),
        f"LEARNER'S REQUIREMENTS RECORD (for checking that numbers are cited):\n{requirements_text}"
        if requirements_text and p.template != "requirements" else None,
        f"DECISION RECORD TO GRADE:\n{re.sub(r'<!--.*?-->', '', text, flags=re.S)}",
    ]))
    grade = grade_fn(GRADER_SYSTEM, prompt, GRADE_SCHEMA)

    # The verdict alone isn't trusted: code applies the bar too.
    criteria = grade.get("criteria", [])
    met = sum(1 for c in criteria if c.get("met"))
    passed = (grade.get("verdict") == "pass" and grade.get("specific_to_app") is True
              and len(criteria) >= len(p.rubric) and met >= len(p.rubric) - 1)
    return Review(passed, grade=grade)
