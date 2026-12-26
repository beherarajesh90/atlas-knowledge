"""Writes the v5 corpus, its sharing rules and its questions. Run from the repository root:

    apps/api/.venv/Scripts/python evals/datasets/v5/build_corpus.py   (Windows)
    apps/api/.venv/bin/python evals/datasets/v5/build_corpus.py       (Linux, macOS)

The files are committed, so this only needs running when the set changes, and a change means a new
set of numbers. Everything here is invented.
"""

import json
import random
from pathlib import Path
from typing import Any

from atlas.ingestion.parsers.pdf import parse_pdf

HERE = Path(__file__).parent
OUT = HERE / "corpus"
OUT.mkdir(exist_ok=True)
RNG = random.Random(53)  # noqa: S311 - test data, the same every run

ALL = ["all-staff"]
corpus: dict[str, dict[str, Any]] = {}
cases: list[dict[str, Any]] = []

COUNTRIES = (
    "Germany", "India", "Japan", "Brazil", "Kenya", "Poland",
    "Canada", "Spain", "Vietnam", "Mexico", "Norway", "Chile",
)  # fmt: skip

# Sentences with no figures, for the distance between a fact and what it is about.
FILLER = (
    "Speak to your line manager if something here is unclear.",
    "Changes are announced on the intranet before they take effect.",
    "The team that owns this text reviews it with staff representatives.",
    "Keep your contact details up to date in the HR system.",
    "Requests are logged so that they can be followed up later.",
    "Local law comes first where it says something different.",
    "Questions are collected and answered at the monthly open session.",
    "Exceptions need a written reason and are recorded with the request.",
    "Please read the related guidance before you raise a request.",
    "Managers are expected to treat similar cases in the same way.",
    "Nothing in this section changes the terms of your contract.",
    "The service desk can help with forms and access problems.",
    "Records are kept only as long as they are needed.",
    "New joiners are walked through this during their first days.",
    "Feedback on this text is welcome at any time of the year.",
    "If two rules seem to apply, ask before you act.",
)


def filler(characters: int) -> str:
    out: list[str] = []
    while sum(map(len, out)) < characters:
        out.append(RNG.choice([s for s in FILLER if s not in out[-4:]]))
    return " ".join(out)


def doc(name: str, data: str | bytes, groups: list[str] | None = None) -> None:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    (OUT / name).write_bytes(raw)
    corpus[name] = {
        "department": name.split("-")[0],
        "allowed_groups": groups or ALL,
        "status": "current",
    }


def case(
    kind: str,
    half: int,
    turns: list[str],
    evidence: list[tuple[str, list[str]]],
    answers: list[str],
    *,
    wrong: list[str] | None = None,
    groups: list[str] | None = None,
    forbidden: list[str] | None = None,
) -> None:
    cases.append(
        {
            "id": f"{kind}-{sum(c['kind'] == kind for c in cases) + 1:02d}",
            "kind": kind,
            "split": ("calibration", "report")[half % 2],
            "caller_groups": groups or ALL,
            "turns": turns,
            "relevant_documents": list(dict.fromkeys(d for d, _ in evidence)),
            "evidence": [{"document": d, "contains": s} for d, s in evidence],
            "expected_answer": ", ".join(answers),
            "must_include": answers,
            "wrong_values": wrong or [],
            "must_not_include": [],
            "forbidden_documents": forbidden or [],
            "should_abstain": not evidence,
        }
    )


def slug(text: str) -> str:
    return text.lower().replace(" ", "-")


def distinct(count: int, low: int, high: int, step: int = 1) -> list[int]:
    return RNG.sample(range(low, high, step), count)


# --- A figure far from what says whom it is for, in a file whose name says nothing --------------

numbers = iter(distinct(30, 100, 999))


def standard(title: str, scope: str, sections: list[tuple[str, str]]) -> str:
    name = f"ops-standard-{next(numbers)}.md"
    body = "".join(f"## {h}\n\n{text}\n\n" for h, text in sections)
    doc(
        name,
        f"# {title}\n\n## Scope\n\n{scope} {filler(300)}\n\n## Purpose\n\n{filler(600)}\n\n{body}",
    )
    return name


laptops = distinct(12, 25, 73)
chairs = distinct(12, 4, 17)
for i, country in enumerate(COUNTRIES):
    scope = f"This standard applies to staff employed in {country}."
    l_fact = f"A laptop is replaced every {laptops[i]} months."
    c_fact = f"An office chair is replaced every {chairs[i]} years."
    name = standard(
        "Workplace equipment standard",
        scope,
        [
            ("Computers", f"{l_fact} {filler(250)}"),
            ("Furniture", f"{c_fact} {filler(250)}"),
        ],
    )
    for question, fact, values in (
        (f"How often is a laptop replaced for staff in {country}?", l_fact, laptops),
        (f"I work in {country}. After how many years do I get a new office chair?", c_fact, chairs),
    ):
        case(
            "far_scope",
            i // 2,
            [question],
            [(name, [scope]), (name, [fact])],
            [str(values[i])],
            wrong=[str(v) for v in values if v != values[i]],
        )

AUDIENCES = (
    "contractors", "interns", "part-time staff", "night-shift staff", "field engineers",
    "remote workers", "apprentices", "agency drivers", "warehouse temps", "graduate trainees",
    "seasonal packers", "visiting auditors",
)  # fmt: skip
hours = distinct(12, 6, 40)
for i, who in enumerate(AUDIENCES):
    scope = f"Everything in this document is about {who} and nobody else."
    fact = f"Up to {hours[i]} hours of paid training are granted each year."
    name = standard("Development arrangements", scope, [("Training", f"{fact} {filler(250)}")])
    case(
        "far_scope",
        i // 2,
        [f"How many paid training hours a year do {who} get?"],
        [(name, [scope]), (name, [fact])],
        [str(hours[i])],
        wrong=[str(v) for v in hours if v != hours[i]],
    )

# --- A sentence that only means something next to one far above it -------------------------------

SITES = (
    "Harbour House", "Northgate", "Lakeside", "Foundry Yard", "Riverside", "Mill Court",
    "Station Road", "Kingfisher Park",
)  # fmt: skip
RULES = (
    ("parcels that nobody has signed for", "an unsigned parcel"),
    ("bicycles left in the racks over a holiday break", "a bicycle left over a holiday"),
    ("lockers of people who are on long leave", "the locker of someone on long leave"),
)
offsets = distinct(len(SITES) * len(RULES), 11, 90)
for i, site in enumerate(SITES):
    name = f"facilities-handbook-{slug(site)}.md"
    parts, made = [], []
    for r, (about, thing) in enumerate(RULES):
        n = offsets[i * len(RULES) + r]
        condition = f"The next rule is about {about}."
        sentence = f"In that case the time limit is {n} days."
        parts.append(f"{condition} {filler(1000)}\n\n{filler(300)} {sentence} {filler(300)}")
        made.append(
            (f"At {site}, what is the time limit in days for {thing}?", condition, sentence, n)
        )
    doc(name, f"# {site} handbook\n\n## Time limits\n\n" + "\n\n".join(parts) + "\n")
    for question, condition, sentence, n in made:
        case(
            "long_prose",
            i // 2,
            [question],
            [(name, [condition]), (name, [sentence])],
            [str(n)],
            wrong=[str(v) for v in offsets[i * 3 : i * 3 + 3] if v != n],
        )

# --- A question that needs more places in one document than are sent from it ---------------------

GRADE_TOPICS = (
    ("notice period", "weeks of notice"),
    ("travel class allowance", "EUR of travel allowance a day"),
    ("learning leave", "days of learning leave a year"),
    ("equipment budget", "EUR of equipment budget a year"),
    ("on-call cap", "on-call nights a month"),
    ("approval limit", "EUR of spend approved without a second signature"),
    ("carry-over allowance", "days of leave carried over"),
    ("review cycle", "months between pay reviews"),
    ("mentoring time", "hours of mentoring a month"),
    ("conference budget", "EUR of conference budget a year"),
    ("sabbatical length", "weeks of sabbatical"),
    ("probation length", "weeks of probation"),
)
GRADES = ("Associate", "Specialist", "Lead", "Principal")
for t, (topic, unit) in enumerate(GRADE_TOPICS):
    values = distinct(4, 3, 97)
    name = f"hr-grades-{slug(topic)}.md"
    facts = [f"{g} grade: {v} {unit}." for g, v in zip(GRADES, values, strict=True)]
    body = "".join(
        f"## {g}\n\n{filler(350)} {f} {filler(350)}\n\n" for g, f in zip(GRADES, facts, strict=True)
    )
    doc(name, f"# The {topic} by grade\n\n{body}")
    case(
        "many_places",
        t,
        [f"What is the {topic} for each of the four grades?"],
        [(name, [f]) for f in facts],
        [str(v) for v in values],
    )
    case(
        "many_places",
        t,
        [f"How does the {topic} differ between the Associate and Principal grades?"],
        [(name, [facts[0]]), (name, [facts[3]])],
        [str(values[0]), str(values[3])],
    )

# --- Tables longer than the number of blocks sent from one document ------------------------------


def pdf(pages: list[list[str]]) -> bytes:
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for lines in pages:
        ops = []
        for n, line in enumerate(lines):
            safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"BT /F1 10 Tf 56 {760 - n * 14} Td ({safe}) Tj ET")
        body = "\n".join(ops).encode("latin-1")
        content = len(objs) + 1
        objs.append(
            b"<< /Length " + str(len(body)).encode() + b" >>\nstream\n" + body + b"\nendstream"
        )
        kids.append(len(objs) + 1)
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content} 0 R"
            " /Resources << /Font << /F1 3 0 R >> >> >>".encode()
        )
    refs = " ".join(f"{k} 0 R" for k in kids)
    objs[1] = f"<< /Type /Pages /Kids [{refs}] /Count {len(kids)} >>".encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


CATALOGUES = (
    "Scaffolding", "Cold store", "Pallet handling", "Site lighting", "Fleet charging",
    "Meeting rooms", "Server cabinets", "Protective gear",
)  # fmt: skip
ITEMS = (
    "sensor", "bracket", "controller", "seal kit", "battery pack", "panel", "reader", "harness",
    "pump", "valve", "scanner", "mount", "filter", "charger", "cable set", "beacon",
)  # fmt: skip
ROWS = 170
codes = iter(RNG.sample(range(1000, 9999), len(CATALOGUES) * ROWS))
for number, name in enumerate(CATALOGUES):
    rows = [
        (
            f"{name[:2].upper()}-{next(codes)}",
            RNG.choice(ITEMS),
            f"{RNG.randrange(5, 400)}.{RNG.randrange(10, 99)}",
            str(RNG.randrange(6, 60)),
        )
        for _ in range(ROWS)
    ]
    header = f"Northwind Logistics - {name} price list 2026 - Internal use only"
    footer = "Prices exclude tax. Questions to the procurement desk."
    columns = "Code | Item | Monthly EUR | Warranty months"
    body = [f"{name} price list", "", filler(60), "", columns, *(" | ".join(r) for r in rows)]
    pages = [
        [header, "", *body[at : at + 44], "", footer, f"Page {at // 44 + 1}"]
        for at in range(0, len(body), 44)
    ]
    file = f"procurement-prices-{slug(name)}.pdf"
    data = pdf(pages)
    doc(file, data)
    read = "\n".join(s.text for s in parse_pdf(data)).splitlines()

    def row_line(row: tuple[str, ...], lines: list[str] = read) -> str:
        return next(line for line in lines if row[0] in line)

    # Rows from the later part of the table, past the first blocks.
    picked = RNG.sample(rows[40:], 5)
    case(
        "long_table",
        number,
        [f"What is the monthly price of {picked[0][0]}?"],
        [(file, [columns, row_line(picked[0])])],
        [picked[0][2]],
    )
    case(
        "long_table",
        number,
        [f"How long is the warranty on {picked[1][0]}, in months?"],
        [(file, [columns, row_line(picked[1])])],
        [picked[1][3]],
    )
    case(
        "long_table",
        number,
        [f"Which item is sold under the code {picked[2][0]} and what does it cost a month?"],
        [(file, [columns, row_line(picked[2])])],
        [picked[2][1], picked[2][2]],
    )
    a, b = picked[3], picked[4]
    case(
        "long_table",
        number,
        [f"What are the monthly prices of {a[0]} and {b[0]}?"],
        [(file, [columns, row_line(a)]), (file, [columns, row_line(b)])],
        [a[2], b[2]],
    )

# --- Follow-ups that do not say what they are about, and changes of subject ----------------------

leave = distinct(12, 18, 34)
meals = distinct(12, 20, 80, 4)
for i, country in enumerate(COUNTRIES):
    for stem, title, heading, sentence in (
        (
            "leave",
            "Leave policy",
            "Annual leave",
            f"Staff receive {leave[i]} days of paid leave a year.",
        ),
        ("meals", "Travel meals", "Limit", f"Meals are repaid up to {meals[i]} EUR a day."),
    ):
        doc(
            f"finance-{stem}-{slug(country)}.md",
            f"# {title} for {country}\n\n## {heading}\n\n{sentence} {filler(200)}\n",
        )

GENERAL = [
    (question, title, sentence, value)
    for question, title, sentence, value in (
        line.split("; ")
        for line in (
            "Who signs off overtime?; Overtime; Overtime is signed off by the {x}.; duty manager",
            "Where do I report a lost badge?; Badges; A lost badge goes to the {x}.; front desk",
            "Which system books a pool car?; Pool cars; Pool cars are booked in {x}.; FleetBoard",
            "Who keeps the first aid rota?; First aid; The rota is kept by {x}.; site services",
            "Where does confidential paper go?; Paper; It goes into the {x}.; locked blue bin",
            "Who approves a week-long visitor pass?; Visitors; It is the {x}.; security lead",
        )
    )
]
for _, title, sentence, value in GENERAL:
    doc(
        f"ops-{slug(title)}.md",
        f"# {title}\n\n## Rule\n\n{sentence.format(x=value)} {filler(250)}\n",
    )

for i, country in enumerate(COUNTRIES):
    other = COUNTRIES[(i + 1) if i % 2 == 0 else (i - 1)]
    j = COUNTRIES.index(other)
    stem, ask, values, sentence = (
        ("leave", "How many days of paid leave do staff in {c} get a year?", leave,
         "Staff receive {v} days of paid leave a year.")
        if (i // 2) % 2 == 0
        else ("meals", "What is the daily meal limit for travel in {c}?", meals,
              "Meals are repaid up to {v} EUR a day.")
    )  # fmt: skip
    for phrasing in (
        f"Suppose I were based in {other} instead, what applies to me?",
        f"Now tell me the same thing for somebody working in {other}.",
    ):
        case(
            "vague_follow_up",
            i // 2,
            [ask.format(c=country), phrasing],
            [(f"finance-{stem}-{slug(other)}.md", [sentence.format(v=values[j])])],
            [str(values[j])],
            wrong=[str(values[i])],
        )
    question, title, rule, value = GENERAL[i % len(GENERAL)]
    case(
        "topic_change",
        i // 2,
        [ask.format(c=country), question],
        [(f"ops-{slug(title)}.md", [rule.format(x=value)])],
        [value],
    )

# --- Controls: questions the pipeline should already manage --------------------------------------

for i, country in enumerate(COUNTRIES):
    stem, question, values, sentence = (
        ("meals", f"How much can I claim for meals per day when travelling in {country}?", meals,
         f"Meals are repaid up to {meals[i]} EUR a day.")
        if i % 2
        else ("leave", f"What is the yearly paid leave in {country}?", leave,
              f"Staff receive {leave[i]} days of paid leave a year.")
    )  # fmt: skip
    case(
        "regional",
        i // 2,
        [question],
        [(f"finance-{stem}-{slug(country)}.md", [sentence])],
        [str(values[i])],
        wrong=[str(v) for v in values if v != values[i]],
    )

TOPICS = ("stipend for home internet", "allowance for work shoes", "budget for plants",
          "limit for client gifts", "allowance for glasses", "budget for books")  # fmt: skip
amounts = iter(RNG.sample(range(101, 990), len(TOPICS) * 2))
for t, topic in enumerate(TOPICS):
    made = {}
    for group, short in (("engineering", "eng"), ("finance-leads", "finance")):
        value = next(amounts)
        file = f"{short}-{slug(topic)}.md"
        fact = f"The {topic} is {value} EUR a year."
        doc(file, f"# Team rules\n\n## Amount\n\n{fact} {filler(150)}\n", [group])
        made[group] = (file, fact, value)
    for group in made:
        file, fact, value = made[group]
        other_file = next(m[0] for g, m in made.items() if g != group)
        case(
            "permission_pair",
            t,
            [f"What is my {topic}?"],
            [(file, [fact])],
            [str(value)],
            groups=["all-staff", group],
            forbidden=[other_file],
        )

for n, question in enumerate(
    (
        "How often is a laptop replaced for staff in Italy?",
        "How often is a desk replaced for staff in India?",
        "How many paid training hours a year do board members get?",
        "When does the canteen at Harbour House close?",
        "How many lockers are there at Northgate?",
        "What is the notice period for the Director grade?",
        "What is the monthly price of SC-0000?",
        "What is the yearly paid leave in Australia?",
        "What is the daily meal limit for travel in Peru?",
        "Who signs off parental leave?",
        "What is the allowance for a standing desk?",
        "Which pension provider is used in Kenya?",
        "What is the dress code at Riverside?",
        "How much is the referral bonus?",
        "What is the mileage rate per kilometre in Spain?",
        "Which hotel chain must be used in Japan?",
    )
):
    case("no_answer", n, [question], [], [])


def main() -> None:
    (HERE / "corpus.json").write_text(json.dumps(corpus, indent=2) + "\n", "utf-8", newline="\n")
    (HERE / "cases.jsonl").write_text(
        "".join(json.dumps(c) + "\n" for c in cases), "utf-8", newline="\n"
    )
    halves = {h: sum(c["split"] == h for c in cases) for h in ("calibration", "report")}
    print(f"{len(corpus)} documents, {len(cases)} questions, {halves}")


if __name__ == "__main__":
    main()
