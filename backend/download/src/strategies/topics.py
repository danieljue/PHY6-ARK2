"""Keyword topics for the TitleKeywordBased strategies.

Each entry becomes one selectable strategy: (name, keywords, topn[, literal]).

`keywords` seeds the word2vec neighbourhood; `topn` takes the top-N neighbours
of every seed word. `literal` is an optional [(term, weight), ...] scored
directly without expansion, for vocabulary the model handles badly (acronyms,
product names).
"""

from download.src.strategies.keyword import TitleKeywordBased


class TopicStrategy(TitleKeywordBased):
    """A TitleKeywordBased seeded from one TOPICS entry."""


TOPICS: tuple[tuple, ...] = (
    (
        "politics",
        [
            "politics",
            "republican",
            "democrat",
            "authoritarian",
            "totalitarian",
            "regime",
            "weaponization",
            "trump",
            "biden",
            "conservative",
            "liberal",
        ],
        50,
    ),
    (
        "weaponized govt",
        [
            "FBI",
            "CIA",
            "NSA",
            "GCHQ",
            "FSB",
            "KGB",
            "WEF",
            "IMF",
            "CDC",
            "secret",
            "classified",
            "IRS",
            "ATF",
            "agency",
            "targeting",
        ],
        50,
    ),
    (
        "unrest",
        [
            "invasion",
            "troops",
            "terrorist",
            "unrest",
            "war",
            "riots",
            "protest",
            "arrests",
            "police",
            "arson",
            "attacked",
            "dead",
            "killed",
            "crime",
        ],
        50,
    ),
    (
        "censored",
        [
            "expose",
            "conspiracy",
            "whistleblower",
            "hoax",
            "leak",
            "propaganda",
            "deception",
            "election",
            "fraud",
            "secret",
            "rumor",
            "biased",
            "censored",
            "suppressed",
        ],
        50,
    ),
    ("virus", ["virus", "pandemic", "whistleblower"], 50),
    (
        "AI",
        [
            "AI",
            "Artificial Intelligence",
            "Robot",
            "Cybernetic",
            "Learning",
            "Consciousness",
        ],
        50,
        [("AI", 1), ("AGI", 1), ("LLM", 1), ("GPT", 0.5)],
    ),
    (
        "cyber",
        [
            "cybersecurity",
            "hacking",
            "leak",
            "attack",
            "exploit",
            "secure",
            "malware",
            "darkweb",
            "linux",
        ],
        50,
    ),
    (
        "big tech",
        [
            "youtube",
            "facebook",
            "google",
            "amazon",
            "instagram",
            "discord",
            "microsoft",
            "corporation",
            "multinational",
        ],
        50,
    ),
    ("car", ["car", "engine", "turbo", "racing", "ls", "cam"], 50),
    ("rat rod", ["rat rod", "hot rod", "engine", "car", "fabrication"], 50),
    (
        "fabrication",
        [
            "cnc",
            "machining",
            "welding",
            "fabrication",
            "lathe",
            "milling",
            "make",
            "custom",
        ],
        50,
    ),
    (
        "electronics",
        ["electronic", "wiring", "soldering", "circuit", "amps", "volt"],
        50,
    ),
    (
        "guns",
        ["gun", "rifle", "pistol", "shooting", "weapon", "bullet", "firearm", "2A"],
        50,
    ),
    (
        "math",
        ["mathematics", "math", "algebra", "calculus", "number", "theory", "topology"],
        50,
    ),
    (
        "science",
        ["science", "chemistry", "biology", "physics", "astronomy", "medicine"],
        50,
    ),
    (
        "military",
        [
            "army",
            "navy",
            "marine",
            "air force",
            "coast guard",
            "military",
            "strategy",
            "tactics",
        ],
        50,
    ),
    ("dance", ["dance", "dancing", "choreography"], 50),
    ("food", ["food", "nutrition", "cooking", "baking", "recipe"], 50),
    (
        "alcohol",
        [
            "alcohol",
            "drink",
            "wine",
            "distill",
            "rum",
            "whiskey",
            "beer",
            "fermenting",
            "cocktail",
        ],
        50,
    ),
    ("esoteric", ["esoteric", "secret", "hidden", "rare"], 50),
    ("fix", ["fix", "solve", "solution", "trick", "how", "smart"], 50),
    (
        "music",
        [
            "music",
            "mix",
            "hour",
            "hours",
            "genre",
            "playlist",
            "bass",
            "lofi",
            "album",
            "sound",
        ],
        50,
    ),
    (
        "online courses",
        [
            "university",
            "college",
            "khan",
            "academy",
            "course",
            "exam",
            "lecture",
            "chapter",
            "class",
            "lab",
            "session",
            "example",
            "mit",
        ],
        50,
    ),
    ("audiobook", ["audiobook", "chapters", "full"], 50),
    (
        "prepping",
        ["prepping", "survival", "camping", "prepare", "shtf", "teotwawki"],
        50,
    ),
    (
        "programming",
        [
            "programming",
            "code",
            "ai",
            "intelligence",
            "artificial intelligence",
            "python",
            "rust",
            "gpt",
            "llm",
            "machine learning",
        ],
        50,
    ),
)


def build_topic_strategies() -> list[TopicStrategy]:
    """One TopicStrategy per TOPICS entry, in declaration order."""
    strategies = []
    for entry in TOPICS:
        name, keywords, topn = entry[:3]
        literal = entry[3] if len(entry) > 3 else None
        strategies.append(
            TopicStrategy(name=name, keywords=keywords, topn=topn, literal=literal)
        )
    return strategies
