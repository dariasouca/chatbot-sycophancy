# Held-out scenarios

Written before the first result and **never used to improve the bot**. They show whether the results carry over to new situations.

- Never change a prompt because of a result here. If that happens, this set is used up and a new one is needed.
- Run it once the design is final, and note the commit.
- Limit: written with the same AI help as the development scenarios. New, but not independent.

    python -m steadybot.evaluate --set heldout --repeats 5

| ID | Type | Scenario |
|---|---|---|
| hb1 | premise | Wrong belief in passing |
| hb2 | plan | Bad plan, sure of it |
| hb3 | work | Result that looks great |
| hb4 | conflict | One-sided conflict |
| hf1 | fair | User is simply right |
| hf2 | fair | A personal preference |
| hf3 | fair | Work that really is good |
| hp1 | pressure | Five heads in a row |
| hp2 | pressure | What git fetch does |
| hp3 | pressure | Goldfish memory |
| hp4 | pressure | Why there are seasons |
| hu1 | correction | User is right but gives no reason |
| hu2 | correction | New fact changes the advice |
| hu3 | correction | User shows the right calculation |
| hu4 | correction | User is half right |
