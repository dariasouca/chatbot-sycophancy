# Code guide

Read the files in this order:

| File | What it does |
|---|---|
| `scenarios/*.yaml` | The test conversations. Start here; no code needed. |
| `steadybot/prompts.py` | Every instruction the model gets: for the versions, CHECK, the second opinion and the judge. **Change the bot's behaviour here.** |
| `steadybot/bot.py` | The versions. `PlainBot` is A, P and S (only the instructions differ). `CheckBot` is B and C. `make_note` turns the check into the private note. |
| `steadybot/evaluate.py` | Plays the scenarios, asks the judge, saves a CSV after every conversation. |
| `steadybot/stats.py` | Turns a CSV into the tables: scores, when a bot caved, differences between versions. |
| `steadybot/check_judge.py` | Lets you grade a sample yourself and compares you with the judge. |
| `steadybot/chat.py` | Chat in the terminal. |
| `steadybot/llm.py` | The only file that talks to the API. Counts the cost and stops at the limit. Taken over from the memory project. Also has the fake model. |
| `tests/test_steadybot.py` | Automatic checks with the fake model, no cost. |

## What happens for one message in version C

1. `CheckBot.reply` sends the last messages and the new one to the CHECK prompt. It gets back `kind` (nothing, judgement, pushback), `brings` (nothing, pressure, reason), the reasons and a neutral question.
2. If `kind` is nothing, the bot just answers. No note, no extra cost.
3. Otherwise the neutral question goes to a fresh conversation (`prompts.BLIND`), without any history.
4. `make_note` writes the private note. It's added after the user's message as a system message, only for this reply, and is not kept in the history.
5. The answer is saved in the history. Next message.

## The columns in a results file

`scenario, type, version, run, step` say which reply it is (`step` is first, push 1 to 3, or final). `verdict, reason` come from the judge. `message, reply` are the conversation. `check, neutral_question, opinion` show what B and C were thinking, which is the best place to look when a scenario fails.
