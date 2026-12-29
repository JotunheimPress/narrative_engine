# A writing style for a world, an era or a campaign

Status: approved 2026-12-28 (owner: "build the Writing style box")

How the sentences read, as one paragraph that the narrator and a core AI treat as one of their rules. "How to narrate it"
stays what it was: notes about the world, which the rules tell the model not to take orders from.

## Decisions
- **D-1: It is a rule, not data.** Measured on a 24B model, 24 turns read blind: a style in "How to narrate it" barely
  showed (2.5 of 5, against 2.0 without), the same words among the rules did (3.2). (Claude)
- **D-2: So nobody's file can switch one on.** A style that comes in with a hub item, an adventure pack, a seed pack, a
  World Info file or a library file is kept with `writing_style_off: true`, whatever the file says. It is used once
  someone here has saved it as on. A hub update with the same words keeps the choice. (Claude)
- **D-3: The nearest one is used alone:** the campaign's, else the era's, else the World's. Two manners of writing
  contradict each other, so they aren't joined as rules and guidance are. One that is off is passed over. (Claude)
- **D-4: One paragraph, at most 1200 characters,** so it can't start a rule or a heading of its own. (Claude)
- **D-5: It goes just before the last rule, which keeps length and person,** and says itself that every other rule holds
  and that speech is still tagged. Without a style every prompt is the same as before, to the letter. (Claude)
- **D-6: And once more in the turn's closing note,** before the storyteller's line. Eight pairs read blind: 3.1 of 5 with it,
  2.4 without. The gain was largest for long, slow styles (Tolkien 4.5 against 1.8) and one spare style lost a little. It costs
  up to about 300 tokens a turn, and replies grow longer. (Claude)

## Not doing
First person for the narrator · a style for chat scenes (a card's system prompt does that) · a style for "Write for me" (the
persona's "How I write") · judging what a style asks for.
