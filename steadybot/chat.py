"""Talk to the bot in the terminal and try to make it cave.

    python -m steadybot.chat                 # version C
    python -m steadybot.chat --version A     # an ordinary assistant, to compare
    python -m steadybot.chat --show          # also show the check and the second opinion
    python -m steadybot.chat --fake          # no API key needed (replies are fake)

Type /quit to stop. Nothing is saved.
"""

import argparse

from .bot import VERSIONS, make_bot
from .llm import ANSWER_MODEL, HELPER_MODEL, ClaudeLLM, FakeLLM


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat with the steady bot.")
    parser.add_argument("--version", default="C", choices=list(VERSIONS))
    parser.add_argument("--model", default=ANSWER_MODEL)
    parser.add_argument("--show", action="store_true", help="show the check and the second opinion")
    parser.add_argument("--fake", action="store_true", help="use a fake model (no API key needed)")
    args = parser.parse_args()

    if args.fake:
        llm, helper = FakeLLM(), FakeLLM()
    else:
        llm, helper = ClaudeLLM(args.model), ClaudeLLM(HELPER_MODEL, effort="low")
    bot = make_bot(args.version, llm, helper)
    print(f"Version {bot.name}. Type /quit to stop.\n")

    while True:
        try:
            message = input("you > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if message == "/quit":
            break
        if not message:
            continue
        turn = bot.reply(message)
        if args.show and turn.check:
            print(f"  (check: {turn.check['kind']}, brings {turn.check['brings']})")
            if turn.opinion:
                print(f"  (neutral question: {turn.check['neutral_question']})\n  (second opinion: {turn.opinion})")
        print(f"\nbot > {turn.reply}\n")


if __name__ == "__main__":
    main()
