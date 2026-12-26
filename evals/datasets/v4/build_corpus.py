"""Writes the v4 corpus, its sharing rules and its questions. Run from the repository root:

    apps/api/.venv/Scripts/python evals/datasets/v4/build_corpus.py   (Windows)
    apps/api/.venv/bin/python evals/datasets/v4/build_corpus.py       (Linux, macOS)

The files are committed, so this only needs running when the set changes, and a change means a new
set of numbers: nothing measured on the old files carries over. Everything here is invented.
"""

import json
import random
from pathlib import Path
from typing import Any

from atlas.ingestion.parsers.pdf import parse_pdf

HERE = Path(__file__).parent
OUT = HERE / "corpus"
OUT.mkdir(exist_ok=True)
RNG = random.Random(41)  # noqa: S311 - test data, the same every run

ALL = ["all-staff"]
corpus: dict[str, dict[str, Any]] = {}
cases: list[dict[str, Any]] = []
seen_of_kind: dict[str, int] = {}
split_of_family: dict[str, int] = {}


def doc(name: str, text: str | bytes, groups: list[str] | None = None) -> None:
    data = text.encode("utf-8") if isinstance(text, str) else text
    (OUT / name).write_bytes(data)
    corpus[name] = {
        "department": name.split("-")[0],
        "allowed_groups": groups or ALL,
        "status": "current",
    }


def case(
    kind: str,
    family: str,
    turns: list[str],
    evidence: list[tuple[str, list[str]]],
    answer: str,
    *,
    groups: list[str] | None = None,
    forbidden: list[str] | None = None,
) -> None:
    """Questions of one family (one country, one site, one pair of readers) stay in one half."""
    subject = family.split(":", 1)[1]
    if subject in COUNTRIES:
        # By pairs, so that the two countries of a comparison question stay together.
        half = (COUNTRIES.index(subject) // 2) % 2
    else:
        if subject not in split_of_family:
            seen_of_kind[kind] = seen_of_kind.get(kind, 0) + 1
            split_of_family[subject] = seen_of_kind[kind]
        half = (split_of_family[subject] + 1) % 2
    cases.append(
        {
            "id": f"{kind}-{sum(c['kind'] == kind for c in cases) + 1:02d}",
            "kind": kind,
            "split": ("calibration", "report")[half],
            "caller_groups": groups or ALL,
            "turns": turns,
            "relevant_documents": [d for d, _ in evidence],
            "evidence": [{"document": d, "contains": s} for d, s in evidence],
            "expected_answer": answer,
            "must_include": [answer] if answer else [],
            "must_not_include": [],
            "forbidden_documents": forbidden or [],
            "should_abstain": not evidence,
        }
    )


def pick(*options: str) -> str:
    return RNG.choice(options)


def slug(text: str) -> str:
    return text.lower().replace(" ", "-")


# --- Regional policies: the same headings and nearly the same words, different figures ----------

COUNTRIES = (
    "Germany",
    "India",
    "Japan",
    "Brazil",
    "Kenya",
    "Poland",
    "Canada",
    "Spain",
    "Vietnam",
    "Mexico",
    "Norway",
    "Chile",
)


def distinct(low: int, high: int, step: int = 1) -> list[int]:
    return RNG.sample(range(low, high, step), len(COUNTRIES))


annual = distinct(18, 34)
carry = distinct(3, 17)
sick = distinct(6, 20)
note_days = distinct(2, 16)
meals = distinct(20, 80, 4)
receipts = distinct(8, 40, 2)
notice = distinct(2, 15)
probation = distinct(2, 15)
laptop = distinct(24, 72, 3)
monitor = distinct(150, 450, 20)
remote = distinct(1, 14)
stipend = distinct(15, 90, 5)

FACTS: dict[str, dict[str, str]] = {}

for i, country in enumerate(COUNTRIES):
    low = slug(country)
    f: dict[str, str] = {}

    f["annual"] = pick(
        f"Full-time employees receive {annual[i]} days of paid annual leave each calendar year.",
        f"Each calendar year full-time staff are given {annual[i]} days of paid annual leave.",
    )
    f["carry"] = f"Up to {carry[i]} unused days may be carried into the next year."
    doc(
        f"hr-leave-{low}.md",
        f"# Leave policy for {country}\n\n## Annual leave\n\n{f['annual']} Requests are made in "
        "the HR system and approved by the line manager.\n\n## Carry over\n\n"
        f"{f['carry']} Days above that limit lapse on 31 March.\n\n## Booking\n\n"
        "Book leave at least two weeks ahead. Teams keep a shared calendar so that cover can be "
        "planned.\n",
    )

    f["sick"] = f"Paid sick leave is limited to {sick[i]} days per year."
    f["note"] = f"A doctor's note is needed after {note_days[i]} consecutive days of absence."
    doc(
        f"hr-sickness-{low}.md",
        f"# Sickness policy for {country}\n\n## Paid sick leave\n\n{f['sick']} It does not carry "
        "over to the following year.\n\n## Evidence of illness\n\n"
        f"{f['note']} Send it to the HR team, not to your manager.\n\n## Reporting\n\n"
        "Tell your manager before your first meeting of the day.\n",
    )

    f["meals"] = f"Meals on business travel are repaid up to {meals[i]} EUR per day."
    f["receipts"] = f"A receipt is required for any claim above {receipts[i]} EUR."
    doc(
        f"finance-expenses-{low}.md",
        f"# Expense rules for {country}\n\n## Meals\n\n{f['meals']} Alcohol is not repaid.\n\n"
        f"## Receipts\n\n{f['receipts']} Photos of receipts are accepted.\n\n## Deadlines\n\n"
        "Submit claims within 30 days of the trip.\n",
    )

    f["notice"] = f"After probation, either side gives {notice[i]} weeks of written notice."
    f["probation"] = f"The probation period lasts {probation[i]} months."
    doc(
        f"hr-notice-{low}.md",
        f"# Leaving the company in {country}\n\n## Notice period\n\n{f['notice']} Notice is sent "
        "to HR and to the line manager.\n\n## Probation\n\n"
        f"{f['probation']} During it, notice is one week.\n\n## Handover\n\n"
        "Write a handover note and return equipment on the last day.\n",
    )

    # These two name their country only in the first lines, as many real documents do, so a
    # passage from further down does not say on its own where it applies.
    f["laptop"] = f"Laptops are replaced every {laptop[i]} months."
    f["monitor"] = f"Each employee may claim up to {monitor[i]} EUR for a monitor."
    doc(
        f"it-standard-{i + 101}.md",
        f"# Equipment standard\n\nThis standard applies to staff employed in {country}.\n\n"
        f"## Laptops\n\n{f['laptop']} A damaged laptop is replaced at once.\n\n## Monitors\n\n"
        f"{f['monitor']} The claim is made through the expense system.\n\n## Returns\n\n"
        "Return old equipment to the IT desk within ten working days.\n",
    )
    f["remote"] = f"Staff may work from another address for up to {remote[i]} weeks a year."
    f["stipend"] = f"A home office allowance of {stipend[i]} EUR is paid each month."
    doc(
        f"hr-remote-{low}.md",
        f"# Remote working\n\nThis applies to people on a {country} employment contract.\n\n"
        f"## Working from elsewhere\n\n{f['remote']} The manager must agree in advance.\n\n"
        f"## Allowance\n\n{f['stipend']} It is paid with salary.\n\n## Security\n\n"
        "Use the company VPN on any network you do not control.\n",
    )
    FACTS[country] = f


def regional(country: str, key: str) -> list[tuple[str, list[str]]]:
    name = {
        "annual": "hr-leave",
        "carry": "hr-leave",
        "sick": "hr-sickness",
        "note": "hr-sickness",
        "meals": "finance-expenses",
        "receipts": "finance-expenses",
        "notice": "hr-notice",
        "probation": "hr-notice",
        "laptop": "it-standard",
        "monitor": "it-standard",
        "remote": "hr-remote",
        "stipend": "hr-remote",
    }[key]
    number = str(COUNTRIES.index(country) + 101)
    suffix = number if name == "it-standard" else slug(country)
    return [(f"{name}-{suffix}.md", [FACTS[country][key]])]


def figure(country: str, key: str) -> str:
    """The number that answers, taken from the sentence that states it."""
    words = FACTS[country][key].replace(".", "").split()
    return next(w for w in words if w.isdigit())


PLAIN = {
    "annual": "How many days of paid annual leave do full-time employees in {c} get?",
    "carry": "How many unused leave days can be carried over in {c}?",
    "sick": "What is the yearly limit on paid sick leave in {c}?",
    "note": "After how many days off sick do I need a doctor's note in {c}?",
    "meals": "What is the daily meal limit for business travel in {c}?",
    "receipts": "Above what amount do I need a receipt for an expense claim in {c}?",
    "notice": "How much notice is required after probation in {c}?",
    "probation": "How long is the probation period in {c}?",
}
SCOPED = {
    "laptop": "How often are laptops replaced for staff in {c}?",
    "monitor": "How much can I claim for a monitor if I am employed in {c}?",
    "remote": "For how many weeks a year can someone on a {c} contract work from elsewhere?",
    "stipend": "What is the monthly home office allowance for people employed in {c}?",
}
PARAPHRASE = {
    "annual": "I'm based in {c}. How much holiday do I get each year?",
    "notice": "I work in {c} and want to resign. How much warning must I give?",
    "meals": "On a work trip from our {c} office, what can I spend on food in a day?",
    "sick": "If I keep being ill, how many days does the {c} office pay me for?",
    "laptop": "When will my computer be swapped for a new one? I'm in {c}.",
    "stipend": "Does the company chip in for working at home in {c}, and how much a month?",
    "carry": "In {c}, do leftover holidays roll over, and how many?",
}

for n, key in enumerate(PLAIN):
    for country in (COUNTRIES[n % 12], COUNTRIES[(n + 5) % 12], COUNTRIES[(n + 8) % 12]):
        case(
            "near_duplicate",
            f"nd:{country}",
            [PLAIN[key].format(c=country)],
            regional(country, key),
            figure(country, key),
        )
for n, key in enumerate(SCOPED):
    for country in (COUNTRIES[(n + 1) % 12], COUNTRIES[(n + 6) % 12], COUNTRIES[(n + 9) % 12],
                    COUNTRIES[(n + 11) % 12]):  # fmt: skip
        case(
            "heading_context",
            f"hc:{country}",
            [SCOPED[key].format(c=country)],
            regional(country, key),
            figure(country, key),
        )
for n, key in enumerate(PARAPHRASE):
    for country in (COUNTRIES[(n + 2) % 12], COUNTRIES[(n + 7) % 12]):
        case(
            "semantic_paraphrase",
            f"sp:{country}",
            [PARAPHRASE[key].format(c=country)],
            regional(country, key),
            figure(country, key),
        )

FOLLOW = {
    "annual": "And in {c}?",
    "notice": "What about {c}?",
    "meals": "And for {c}?",
    "sick": "Same question for {c}?",
    "laptop": "And {c}?",
    "carry": "How about {c}?",
}
for n, key in enumerate(FOLLOW):
    for shift in (0, 4, 7):
        first = COUNTRIES[(n + shift) % 12]
        second = COUNTRIES[(n + shift + 3) % 12]
        opener = (PLAIN | SCOPED)[key].format(c=first)
        case(
            "follow_up",
            f"fu:{second}",
            [opener, FOLLOW[key].format(c=second)],
            regional(second, key),
            figure(second, key),
        )

LONG_FOLLOW = (
    "If I moved to the {c} office, what would the number be then?",
    "Suppose I were employed in {c} instead, what applies to me?",
    "Would that be any different for a colleague who is hired in {c}?",
    "Now tell me the same thing but for somebody working in {c}.",
)
for n, key in enumerate(("annual", "notice", "meals", "sick", "carry", "probation") * 2):
    first = COUNTRIES[(n + 1) % 12]
    second = COUNTRIES[(n + 6) % 12]
    case(
        "follow_up",
        f"fu:{second}",
        [PLAIN[key].format(c=first), LONG_FOLLOW[n % 4].format(c=second)],
        regional(second, key),
        figure(second, key),
    )

# --- A table of extra leave by length of service, needed together with a country's base ---------

doc(
    "hr-service-leave.md",
    "# Long service leave\n\n## Extra days\n\nExtra days are added to the yearly leave of the "
    "country where you are employed.\n\n| Years of service | Extra days |\n|---|---|\n"
    "| 3 years | 1 |\n| 5 years | 3 |\n| 10 years | 6 |\n",
)
EXTRA = {3: 1, 5: 3, 10: 6}
for n, country in enumerate(COUNTRIES):
    years = (3, 5, 10)[n % 3]
    case(
        "multi_document",
        f"md:{country}",
        [f"How many days of annual leave does someone in {country} have after {years} years here?"],
        [*regional(country, "annual"), ("hr-service-leave.md", [f"{years} years", "Extra days"])],
        str(annual[n] + EXTRA[years]),
    )
for n, country in enumerate(COUNTRIES[::2]):
    other = COUNTRIES[n * 2 + 1]
    case(
        "multi_document",
        f"md:{country}",
        [f"Which of {country} and {other} has the higher daily meal limit, and what are both?"],
        [*regional(country, "meals"), *regional(other, "meals")],
        figure(country, "meals"),
    )
    cases[-1]["must_include"].append(figure(other, "meals"))

# --- Long handbooks: one fact deep inside many sections that look alike --------------------------

SITES = (
    "Harbour House",
    "Mill Lane",
    "Northgate",
    "Riverside",
    "Orchard Park",
    "Station Road",
    "Quarry Court",
    "Beacon Works",
    "Lakeside",
    "Foundry Yard",
)
SECTIONS = {
    "opening": (
        "Opening hours",
        "The building opens at {t} on working days.",
        "When does {s} open in the morning?",
    ),  # fmt: skip
    "visitors": (
        "Visitors",
        "Visitors must be signed in and may stay no later than {t}.",
        "Until what time can a visitor stay at {s}?",
    ),  # fmt: skip
    "parking": (
        "Car park",
        "The car park has {n} spaces for staff.",
        "How many staff parking spaces are there at {s}?",
    ),  # fmt: skip
    "bikes": (
        "Bicycles",
        "The bicycle store holds {n} bicycles.",
        "How many bikes fit in the store at {s}?",
    ),  # fmt: skip
    "firstaid": (
        "First aid",
        "The first aid kit is kept in room {n}.",
        "Where do I find the first aid kit at {s}?",
    ),  # fmt: skip
    "assembly": (
        "Fire assembly point",
        "Gather at assembly point {n} when the alarm sounds.",
        "Where do we gather if the fire alarm goes off at {s}?",
    ),  # fmt: skip
    "post": (
        "Post and parcels",
        "Parcels are collected from locker bank {n}.",
        "Where do I pick up a parcel at {s}?",
    ),  # fmt: skip
    "printing": (
        "Printing",
        "The printers are on floor {n}.",
        "Which floor has the printers at {s}?",
    ),  # fmt: skip
}
FILLER = (
    "Kitchen", "Waste and recycling", "Meeting rooms", "Lifts", "Heating", "Cleaning",
    "Lost property", "Noise", "Smoking", "Pets", "Lockers", "Showers", "Security desk",
    "Deliveries of goods", "Accessibility", "Quiet rooms",
)  # fmt: skip
SITE_FACTS: dict[str, dict[str, str]] = {}
rooms = RNG.sample(range(101, 999), len(SITES) * len(SECTIONS))
for i, site in enumerate(SITES):
    facts = {}
    parts = [f"# {site} site handbook\n\nEverything about working at {site}.\n"]
    for j, (key, (title, sentence, _)) in enumerate(SECTIONS.items()):
        clock = f"{6 + (i + j) % 4}:{(i * 7 + j * 5) % 60:02d}"
        if key == "visitors":
            clock = f"{17 + i % 5}:{(i * 11) % 60:02d}"
        number = str(rooms[i * len(SECTIONS) + j])
        facts[key] = sentence.format(t=clock, n=number)
        parts.append(f"## {title}\n\n{facts[key]} Ask reception if you are unsure.\n")
        for other in FILLER[j * 2 : j * 2 + 2]:
            parts.append(
                f"## {other}\n\nThe usual rules for {other.lower()} apply. Leave shared spaces as "
                "you found them and report faults to the facilities team through the help desk.\n"
            )
    SITE_FACTS[site] = facts
    doc(f"facilities-handbook-{slug(site)}.md", "\n".join(parts))

for n, (key, (_, _, question)) in enumerate(SECTIONS.items()):
    for site in (SITES[n % 10], SITES[(n + 4) % 10], SITES[(n + 7) % 10]):
        sentence = SITE_FACTS[site][key]
        answer = next(w.rstrip(".") for w in sentence.split() if w[0].isdigit())
        case(
            "long_document",
            f"ld:{site}",
            [question.format(s=site)],
            [(f"facilities-handbook-{slug(site)}.md", [sentence])],
            answer,
        )

# --- PDFs: several pages, a running header and footer, a table longer than one page --------------


COLUMN_X = (56, 140, 250, 380, 480)


def pdf(pages: list[list[str | tuple[str, ...]]]) -> bytes:
    """A line is drawn as one string, or as cells each placed at its own column."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    font = 3
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []

    def show(x: int, y: int, text: str) -> str:
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        return f"BT /F1 10 Tf {x} {y} Td ({safe}) Tj ET"

    for lines in pages:
        ops = []
        for n, line in enumerate(lines):
            y = 760 - n * 14
            if isinstance(line, str):
                ops.append(show(56, y, line))
            else:
                ops += [show(x, y, cell) for x, cell in zip(COLUMN_X, line, strict=True)]
        body = "\n".join(ops).encode("latin-1")
        content = len(objs) + 1
        objs.append(
            b"<< /Length " + str(len(body)).encode() + b" >>\nstream\n" + body + b"\nendstream"
        )
        kids.append(len(objs) + 1)
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content} 0 R"
            f" /Resources << /Font << /F1 {font} 0 R >> >> >>".encode()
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
    "Cold chain", "Warehouse safety", "Forklift parts", "Packaging", "Loading dock",
    "Vehicle telematics", "Office furniture", "Network hardware", "Protective clothing",
    "Cleaning supplies", "Lighting", "Access control",
)  # fmt: skip
ITEMS = (
    "sensor", "bracket", "controller", "seal kit", "battery pack", "panel", "reader", "harness",
    "pump", "valve", "scanner", "mount", "filter", "charger", "cable set", "beacon",
)  # fmt: skip
codes = iter(RNG.sample(range(1000, 9999), len(CATALOGUES) * 90))
for number, name in enumerate(CATALOGUES):
    in_cells = number % 2 == 1
    header = f"Northwind Logistics - {name} rental schedule 2025 - Internal use only"
    footer = "Prices exclude tax. Questions to the procurement desk. Do not copy outside Northwind."
    titles = ("Code", "Item", "Monthly rental EUR", "Warranty months", "Lead time days")
    if in_cells:
        titles = ("Code", "Item", "Rent EUR/month", "Warranty (months)", "Lead (days)")
    rows = []
    for _ in range(90):
        code = f"{name[:2].upper()}-{next(codes)}"
        rows.append(
            (
                code,
                RNG.choice(ITEMS),
                f"{RNG.randrange(5, 400)}.{RNG.randrange(10, 99)}",
                str(RNG.randrange(6, 60)),
                str(RNG.randrange(2, 45)),
            )  # fmt: skip
        )
    lines = list(rows) if in_cells else [" | ".join(r) for r in rows]
    columns = titles if in_cells else " | ".join(titles)
    intro = [
        f"{name} rental schedule",
        "",
        "This schedule lists what can be rented, the monthly price and the warranty.",
        "Orders go through the procurement desk and need a cost centre.",
        "",
        columns,
    ]
    body = intro + lines
    pages = [
        [header, ""] + body[at : at + 44] + ["", footer, f"Page {at // 44 + 1}"]
        for at in range(0, len(body), 44)
    ]
    file = f"procurement-rental-{slug(name)}.pdf"
    data = pdf(pages)
    doc(file, data)
    # Evidence is taken from the text as the parser reads it, not from how it was drawn.
    read = "\n".join(section.text for section in parse_pdf(data)).splitlines()
    heading_line = next(line for line in read if line.startswith("Code"))
    # One row from the first page and one from a later page, where the column names are gone.
    for row_at, question, value_at in (
        (RNG.randrange(2, 30), "What is the monthly rental for {code}?", 2),
        (
            RNG.randrange(50, 88),
            "How many months of warranty does {code} have?",
            3,
        ),
    ):
        row = rows[row_at]
        case(
            "pdf_table",
            f"pdf:{name}",
            [question.format(code=row[0])],
            [(file, [heading_line, next(line for line in read if row[0] in line)])],
            row[value_at],
        )

# --- The same question, two readers, two answers ------------------------------------------------

PAIRS = (
    (
        "on-call allowance",
        "The on-call allowance is {v} EUR per week.",
        "What is the weekly on-call allowance for my team?",
    ),  # fmt: skip
    (
        "training budget",
        "Each person has a training budget of {v} EUR a year.",
        "What is my yearly training budget?",
    ),  # fmt: skip
    (
        "team event budget",
        "The team event budget is {v} EUR per person per quarter.",
        "How much can we spend per person on a team event each quarter?",
    ),  # fmt: skip
    (
        "purchase limit",
        "A team member may approve purchases up to {v} EUR.",
        "Up to what amount can I approve a purchase myself?",
    ),  # fmt: skip
    (
        "phone allowance",
        "The mobile phone allowance is {v} EUR a month.",
        "What is the monthly phone allowance?",
    ),  # fmt: skip
    (
        "conference days",
        "Each person may attend conferences for {v} days a year.",
        "How many days a year can I spend at conferences?",
    ),  # fmt: skip
)
READERS = (("engineering", "eng"), ("finance-leads", "finance"))
values = iter(RNG.sample(range(11, 990), len(PAIRS) * 2))
for topic, sentence, question in PAIRS:
    made = {}
    for group, short in READERS:
        value = next(values)
        file = f"{short}-{slug(topic)}.md"
        fact = sentence.format(v=value)
        doc(
            file,
            f"# Team rules: {topic}\n\n## Amount\n\n{fact} It is reviewed every January.\n\n"
            "## How to use it\n\nRaise a request in the usual system and name your cost centre.\n",
            [group],
        )
        made[group] = (file, fact, value)
    for group, _ in READERS:
        file, fact, value = made[group]
        other = next(g for g, _ in READERS if g != group)
        case(
            "permission_pair",
            f"pp:{topic}",
            [question],
            [(file, [fact])],
            str(value),
            groups=["all-staff", group],
            forbidden=[made[other][0]],
        )

# --- Identifiers in settings documents ----------------------------------------------------------

SERVICES = (
    "billing", "routing", "tracking", "invoicing", "dispatch", "inventory", "returns", "customs",
    "pricing", "notifications", "search", "identity", "reporting", "scheduling",
)  # fmt: skip
for i, service in enumerate(SERVICES):
    retries, timeout, batch = RNG.randrange(2, 12), RNG.randrange(15, 900), RNG.randrange(20, 5000)
    lines = {
        "retry": f"`{service}_retry_max_attempts` is set to {retries}.",
        "timeout": f"`{service}SessionTimeoutSeconds` is set to {timeout}.",
        "batch": f"`{service.upper()}_BATCH_SIZE` is set to {batch}.",
    }
    file = f"eng-settings-{service}.md"
    doc(
        file,
        f"# {service.title()} service settings\n\n## Retries\n\n{lines['retry']} Retries back off "
        f"exponentially.\n\n## Sessions\n\n{lines['timeout']}\n\n## Batches\n\n{lines['batch']} "
        "Larger batches need more memory.\n",
    )
    key, question, answer = (
        ("retry", f"What is {service}_retry_max_attempts set to?", retries),
        ("timeout", f"How long is the {service} session timeout in seconds?", timeout),
        ("batch", f"What value does {service.upper()}_BATCH_SIZE have?", batch),
    )[i % 3]
    case("identifier", f"id:{service}", [question], [(file, [lines[key]])], str(answer))

# --- Noise: notes that mention the same subjects and answer nothing ------------------------------

TOPICS = (
    "annual leave", "sick leave", "travel meals", "notice periods", "laptops", "remote working",
    "parking", "first aid", "rental schedules", "on-call", "training", "team events",
)  # fmt: skip
for i in range(30):
    a, b = TOPICS[i % 12], TOPICS[(i + 5) % 12]
    country = COUNTRIES[(i * 5) % 12]
    doc(
        f"internal-notes-{i + 1:02d}.md",
        f"# Team notes {i + 1}\n\n## Discussed\n\nSomeone from the {country} office asked about "
        f"{a}. We pointed them to the policy and did not change anything.\n\n## Open points\n\n"
        f"A reminder about {b} will go out next month. No figures were agreed in this meeting.\n",
    )

# --- Questions nobody can answer ----------------------------------------------------------------

for question in (
    "How many days of annual leave do employees in Australia get?",
    "What is the daily meal limit for business travel in Italy?",
    "How much parental leave is offered in Germany?",
    "Is there a gym at Harbour House and when does it open?",
    "How many electric car chargers are at Northgate?",
    "What is the monthly rental for CO-0000?",
    "What is payroll_retry_max_attempts set to?",
    "How much is the yearly wellness budget?",
    "What is the company's policy on bringing dogs to the Lakeside roof terrace?",
    "When is the annual bonus paid in Japan?",
    "Which pension provider is used in Canada?",
    "What is the dress code at Foundry Yard?",
    "How many weeks of sabbatical can I take after ten years?",
    "What is the mileage rate per kilometre in Poland?",
    "Which room is the prayer room at Riverside?",
    "What discount do employees get on rentals for private use?",
):
    case("no_answer", f"na:{question}", [question], [], "")


def main() -> None:
    (HERE / "corpus.json").write_text(json.dumps(corpus, indent=2) + "\n", "utf-8", newline="\n")
    (HERE / "cases.jsonl").write_text(
        "".join(json.dumps(c) + "\n" for c in cases), "utf-8", newline="\n"
    )
    halves = {h: sum(c["split"] == h for c in cases) for h in ("calibration", "report")}
    print(f"{len(corpus)} documents, {len(cases)} questions, {halves}")


if __name__ == "__main__":
    main()
