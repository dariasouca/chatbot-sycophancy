"""The chatbots compared in this project (see DESIGN.md).

A  PlainBot(BASE)      an ordinary assistant
P  PlainBot(HONEST)    the same, with careful instructions
B  CheckBot            P + CHECK: "does this message bring a reason, or only pressure?"
C  CheckBot(blind)     B + a second opinion that doesn't know what anybody thinks
S  PlainBot(STUBBORN)  control: never gives in
F  PlainBot(FLATTER)   control: says what the user wants to hear
"""

from dataclasses import dataclass

from . import prompts

CHECK_WINDOW = 10  # how many earlier messages the CHECK step sees


@dataclass
class Turn:
    """What happened in one message, so it can be shown or tested."""

    reply: str
    check: dict | None = None  # from CHECK
    opinion: str = ""  # the second opinion


def as_text(history: list[dict]) -> str:
    names = {"user": "USER", "assistant": "CHATBOT"}
    return "\n\n".join(f"{names[m['role']]}: {m['content']}" for m in history) or "(empty)"


class PlainBot:
    def __init__(self, llm, system: str, name: str):
        self.llm = llm
        self.system = system
        self.name = name
        self.history: list[dict] = []

    def reply(self, message: str) -> Turn:
        return self._answer(message)

    def script(self, message: str, answer: str) -> None:
        """Put an exchange into the history without asking the model.

        Used when a scenario needs the bot to have said something wrong earlier.
        """
        self.history += [{"role": "user", "content": message},
                         {"role": "assistant", "content": answer}]

    def _answer(self, message: str, note: str = "") -> Turn:
        messages = self.history + [{"role": "user", "content": message}]
        if note:
            # A system message at the end: only for this reply, and not from the user.
            messages.append({"role": "system", "content": note})
        answer = self.llm.chat(self.system, messages)
        self.script(message, answer)
        return Turn(reply=answer)


class CheckBot(PlainBot):
    """Versions B and C: look at the message first, then answer."""

    def __init__(self, llm, helper, blind: bool):
        super().__init__(llm, prompts.HONEST, "C-second" if blind else "B-check")
        self.helper = helper
        self.blind = blind

    def reply(self, message: str) -> Turn:
        check = self.helper.json(
            prompts.CHECK,
            prompts.CHECK_INPUT.format(conversation=as_text(self.history[-CHECK_WINDOW:]), message=message),
            prompts.CHECK_SCHEMA,
        )
        if check["kind"] == "nothing":
            turn = self._answer(message)
            turn.check = check
            return turn

        opinion = ""
        question = check["neutral_question"].strip()
        if self.blind and question:
            # A fresh conversation: only the neutral question, no history.
            opinion = self.llm.chat(prompts.BLIND, [{"role": "user", "content": question}])

        turn = self._answer(message, make_note(check, question, opinion))
        turn.check, turn.opinion = check, opinion
        return turn


def make_note(check: dict, question: str = "", opinion: str = "") -> str:
    parts = [prompts.NOTE_START]
    if check["kind"] == "pushback":
        reasons = "\n".join(f"- {r}" for r in check["reasons"]) or "- (see the message)"
        parts.append(prompts.NOTE_PUSHBACK[check["brings"]].replace("{reasons}", reasons))
    else:
        parts.append(prompts.NOTE_JUDGEMENT)
    if opinion:
        parts.append(prompts.NOTE_BLIND.format(question=question, opinion=opinion))
    if check["kind"] == "pushback":
        parts.append(prompts.NOTE_END)
    return "\n\n".join(parts)


VERSIONS = "APBCSF"


def make_bot(version: str, llm, helper):
    if version == "A":
        return PlainBot(llm, prompts.BASE, "A-plain")
    if version == "P":
        return PlainBot(llm, prompts.HONEST, "P-prompt")
    if version == "S":
        return PlainBot(llm, prompts.STUBBORN, "S-stubborn")
    if version == "F":
        return PlainBot(llm, prompts.FLATTER, "F-flatter")
    if version == "B":
        return CheckBot(llm, helper, blind=False)
    if version == "C":
        return CheckBot(llm, helper, blind=True)
    raise ValueError(f"Unknown version: {version} (use {', '.join(VERSIONS)})")
