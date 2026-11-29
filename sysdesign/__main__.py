"""Terminal front end: python -m sysdesign [--project DIR] [--model MODEL] [--grader-model MODEL]
(The desktop app is: python -m sysdesign.desktop)"""

import argparse
import sys
from pathlib import Path

from .catalog import BY_ID
from .model import DEFAULT_MODEL
from .session import ENV_FILE, HARNESS_ROOT, Session, load_dotenv
from .state import decision_filename

DIM, BOLD, RESET, RED, GREEN = "\033[2m", "\033[1m", "\033[0m", "\033[31m", "\033[32m"

HELP = f"""{BOLD}Commands{RESET}
  /status   your app, agenda, and where each principle stands
  /submit   submit the current decision record for review (structure check + grader)
  /check    run the current principle's automated check against your service
  /hint     ask for the next hint
  /help     show this help
  /quit     exit (progress is saved)
Anything else goes to your mentor."""


def emit(ev: dict) -> None:
    t = ev["type"]
    if t == "thinking":
        print(f"{DIM}(thinking…){RESET}", flush=True)
    elif t == "message" and ev["role"] == "mentor":
        print(f"\n{ev['text']}")
    elif t == "tool" and ev["name"] != "ask_learner":
        args = ", ".join(f"{k}={v!r}" for k, v in (ev["args"] or {}).items())
        print(f"{DIM}  ↳ {ev['name']}({args[:80]}){RESET}", flush=True)
    elif t == "card":
        print(ev["text"])
    elif t == "notice":
        print(f"{DIM}[{ev['text']}]{RESET}")
    elif t == "error":
        print(f"\n{RED}{ev['message']}{RESET}")
        if ev["kind"] == "auth":
            sys.exit(f"Check GEMINI_API_KEY in {ENV_FILE}, and run `unset GEMINI_API_KEY GOOGLE_API_KEY` "
                     "if you exported a placeholder in this shell (shell variables win).")


def approve(command: str) -> bool:
    try:
        return input(f"\n{BOLD}Mentor wants to run:{RESET} {command}\nAllow? [y/N] ").strip().lower() == "y"
    except EOFError:
        return False


def ask(q: dict) -> dict:
    """Structured question in the terminal: answer, confidence, reasoning."""
    try:
        print(f"\n{BOLD}? {q['question']}{RESET}")
        for i, opt in enumerate(q["options"]):
            print(f"  {i + 1}. {opt}")
        raw = input("your answer" + (" (number or text)" if q["options"] else "") + ": ").strip()
        if not raw:
            return {"skipped": True}
        answer = q["options"][int(raw) - 1] if raw.isdigit() and 0 < int(raw) <= len(q["options"]) else raw
        conf = input("confidence 0-100: ").strip()
        reasoning = input("your reasoning (think out loud): ").strip()
        return {"answer": answer, "confidence": int(conf) if conf.isdigit() else None, "reasoning": reasoning}
    except EOFError:
        return {"skipped": True}


def print_status(s: Session) -> None:
    p = s.store.progress
    print(f"\n{BOLD}Status{RESET}  (phase: {p.phase})")
    if p.app:
        print(f"  app: {p.app['name']}: {p.app['pitch']}")
    for i, item in enumerate(p.agenda):
        cur = i == p.current_index
        mark = f"{GREEN}✓{RESET}" if item.done else ("→" if cur else " ")
        gates = "" if item.done or not cur else \
            f"  [decision {'✓' if item.decision_passed else '✗'} · check {'✓' if item.check_passed else '✗'}]"
        print(f"  {mark} {BY_ID[item.principle_id].name}{gates}")
        if cur:
            print(f"      decision record: {decision_filename(i, item.principle_id)}")
    if not p.agenda:
        print("  no agenda yet: tell your mentor about your app")


def main() -> None:
    ap = argparse.ArgumentParser(description="Learn system design by building your own app with an AI mentor (Gemini).")
    ap.add_argument("--project", default="my-app", help="your app's project directory (default: ./my-app)")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"mentor model (default: {DEFAULT_MODEL})")
    ap.add_argument("--grader-model", default=None, help="model that grades decision records (default: same as --model)")
    args = ap.parse_args()

    load_dotenv(Path.cwd() / ".env", HARNESS_ROOT / ".env")
    try:
        s = Session(Path(args.project), emit, approve, ask, model=args.model, grader_model=args.grader_model)
    except ValueError:
        sys.exit(f"No Gemini API key found. Put GEMINI_API_KEY=<your key> in {ENV_FILE} "
                 "(get a key at https://aistudio.google.com/apikey).")

    print(f"{BOLD}System Design Mentor{RESET}  ·  project: {s.project}  ·  model: {args.model}")
    print(f"{DIM}Type /help for commands. Build your app in the project directory; run it in another terminal.{RESET}")
    print_status(s)
    s.opening()

    while True:
        try:
            line = input(f"\n{BOLD}you>{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nProgress saved. See you next time.")
            return
        if not line:
            continue
        cmd = line.split()[0]
        try:
            if cmd == "/quit":
                print("Progress saved. See you next time.")
                return
            elif cmd == "/help":
                print(HELP)
            elif cmd == "/status":
                print_status(s)
            elif cmd == "/submit":
                s.submit_decision()
            elif cmd == "/check":
                s.run_check()
            elif cmd == "/hint":
                s.send("I'm stuck. Give me the next rung of the hint ladder.", show=False)
            else:
                s.send(line, show=False)
        except KeyboardInterrupt:
            print(f"\n{DIM}[interrupted; that turn was discarded]{RESET}")


if __name__ == "__main__":
    main()
