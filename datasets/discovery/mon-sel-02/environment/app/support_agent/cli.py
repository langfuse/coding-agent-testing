"""Chat with the assistant in the terminal.

    python -m support_agent.cli --customer C1042
    python -m support_agent.cli --customer C1042 --prompt previous
"""

import argparse
import json

from support_agent.session import Session


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--customer", required=True, help="customer id, e.g. C1042")
    parser.add_argument("--prompt", default="current", help="prompt version in prompts/")
    parser.add_argument("--model", default=None)
    parser.add_argument("--dump", action="store_true", help="print the session log on exit")
    args = parser.parse_args()
    session = Session(args.customer, args.prompt, args.model)
    print(f"Chatting as {args.customer} (prompt {args.prompt}). Ctrl-D to quit.")
    try:
        while True:
            print("peak>", session.send(input("you> ")))
    except (EOFError, KeyboardInterrupt):
        pass
    if args.dump:
        print(json.dumps(session.to_log(), indent=2))


if __name__ == "__main__":
    main()
