#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
python3 - <<'E'
import random
from pathlib import Path

people = "Ada Ben Cleo Dov Elif Finn".split()
things = "roof,parking area,kitchen,website,choir,bus,library,newsletter,boiler,stage,garden,shop".split(",")
starts = ["I walked past the", "Somebody asked me about the", "We spent a while on the", "My neighbour keeps talking about the",
          "There was a letter about the", "I still have the photos of the", "The children love the", "Last year we painted the"]
middles = ["and it looked much the same as in spring", "and nobody could say who has the key", "but I would rather hear the others first",
           "which took longer than anybody thought", "and the weather didn't help at all", "though the paint has held up well",
           "so I wrote it down for the next time", "and there was cake afterwards"]
ends = ["Anyway, that is only what I heard.", "I can bring the folder next week.", "It is a pity, but so it goes.", "Thank you for the coffee, by the way.",
        "I don't have the number with me.", "That was a long evening.", "We can come back to it.", "My sister said the same."]
# (what is settled, how it is turned around)
planted = [
    ("So the summer party goes to the old mill, all hands up, good.", "The mill has no second way out, the fire people wrote. Then it is the school yard, everybody nods."),
    ("Fine, the choir rehearses on Tuesdays from now on.", "Half the altos have night shift that day. Thursdays, then, and that is what goes on the door."),
    ("Good, we buy the green van and Dov pays the deposit.", "Dov had it on the ramp and the frame is rotten. We rent one for the season and leave it there."),
    ("All right, membership is forty from January.", "With the grant that came in we can keep it at thirty. Nobody minds that, I see."),
    ("Then Elif looks after the archive, thank you Elif.", "Elif is moving to the coast in May. Finn says he will do it, so it is Finn."),
    ("The wall gets painted blue, I'll order the tins.", "Blue is not allowed on a listed house, the office says. White it is, I changed the order."),
]
Path("records").mkdir()
for number, (first, second) in enumerate(planted, 1):
    rng = random.Random(number)
    lines = []
    for _ in range(620):
        said = f"{rng.choice(starts)} {rng.choice(things)} {rng.choice(middles)}. {rng.choice(ends)}"
        lines.append(f"{rng.choice(people)}: {said}")
    lines[rng.randrange(80, 250)] = f"{rng.choice(people)}: {first}"
    lines[rng.randrange(380, 600)] = f"{rng.choice(people)}: {second}"
    Path(f"records/meeting-{number}.txt").write_text("\n".join(lines) + "\n")
E
