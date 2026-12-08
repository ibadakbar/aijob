"""Skip listings that need a local language the user doesn't speak.

Two checks, free and offline (no API):
1. The posting itself is written in another language (German, Italian, French,
   Spanish, Portuguese, Dutch, Nordic, Polish, Czech, Japanese, Arabic, …).
2. An English posting that *requires* a language: "fluent German required",
   "native Italian speaker", "C1 French", "Deutschkenntnisse", …
   "German is a plus / nice to have / preferred" does NOT drop the listing.

Languages listed in the user's profile ("Languages you speak") never cause a drop.
"""

from __future__ import annotations

import re
from typing import Iterable

# Common function words per language (lowercase). English is the baseline.
_STOP: dict[str, set[str]] = {
    "english": set("the and of to in for with on is are you we our your will be as at this that or an from by have".split()),
    "german": set("und der die das mit für wir sie ist sind ein eine einen im zu auf bei von dich du ihr unsere oder nicht auch werden über".split()),
    "french": set("le la les et des du une un pour avec nous vous est sont dans sur au aux votre notre en ou pas qui être chez".split()),
    "italian": set("il lo la gli le e di del della per con siamo sono una un nel nella che ai alle tuo nostro nostra essere anche come".split()),
    "spanish": set("el los las y de del una un para con somos son en que por tu nuestro nuestra su más como estar buscamos".split()),
    "portuguese": set("o os as e de do da uma um para com somos são em que por você nosso nossa sua mais como estar buscamos não".split()),
    "dutch": set("de het een en van voor met wij zijn je jij ons onze bij op te ook niet naar wordt hebben".split()),
    "swedish": set("och att det som en ett för med vi är på du av till om har inte våra vår".split()),
    "danish": set("og at det som en et for med vi er på du af til om har ikke vores".split()),
    "norwegian": set("og at det som en et for med vi er på du av til om har ikke våre vår".split()),
    "finnish": set("ja on että se ei ole me olet kanssa sekä tai mutta myös meidän sinun".split()),
    "polish": set("i w na z do że się jest są dla nie oraz jako przez nasz nasza ty".split()),
    "czech": set("a v na z do že se je jsou pro s jako nebo také náš naše ty".split()),
}

# Scripts that mark a non-English posting outright
_SCRIPT = {
    "japanese": re.compile(r"[぀-ヿ]"),
    "chinese": re.compile(r"[一-鿿]"),
    "arabic": re.compile(r"[؀-ۿ]"),
    "korean": re.compile(r"[가-힯]"),
    "russian": re.compile(r"[Ѐ-ӿ]"),
    "greek": re.compile(r"[Ͱ-Ͽ]"),
    "thai": re.compile(r"[฀-๿]"),
}

# Names (and native names) used when a posting asks for a language
LANG_NAMES: dict[str, tuple[str, ...]] = {
    "german": ("german", "deutsch", "deutschkenntnisse"),
    "french": ("french", "français", "francais"),
    "italian": ("italian", "italiano", "italiana"),
    "spanish": ("spanish", "español", "espanol", "castellano"),
    "portuguese": ("portuguese", "português", "portugues"),
    "dutch": ("dutch", "nederlands", "flemish"),
    "swedish": ("swedish", "svenska"),
    "danish": ("danish", "dansk"),
    "norwegian": ("norwegian", "norsk"),
    "finnish": ("finnish", "suomi"),
    "polish": ("polish", "polski"),
    "czech": ("czech", "čeština", "cestina"),
    "estonian": ("estonian", "eesti"),
    "luxembourgish": ("luxembourgish", "lëtzebuergesch"),
    "japanese": ("japanese", "日本語"),
    "chinese": ("mandarin", "cantonese", "chinese"),
    "korean": ("korean",),
    "arabic": ("arabic",),
    "malay": ("malay", "bahasa malaysia", "bahasa melayu"),
    "russian": ("russian",),
    "greek": ("greek",),
    "turkish": ("turkish",),
    "hungarian": ("hungarian",),
    "romanian": ("romanian",),
    "hebrew": ("hebrew",),
    "thai": ("thai",),
}

_SOFT = re.compile(
    r"(?i)\b(plus|bonus|advantage|advantageous|nice[\s-]to[\s-]have|beneficial|helpful|"
    r"preferred|preferable|desirable|asset|welcome|is a benefit|not required|optional|"
    r"would be great|ideally|wünschenswert|von vorteil|un plus|atout)\b"
)
_HARD_AFTER = (
    r"(?:language\s+)?(?:skills?\s+)?(?:is\s+|are\s+)?(?:a\s+)?"
    r"(?:required|requirement|mandatory|a\s+must|must|essential|necessary|needed|compulsory)"
)
_HARD_BEFORE = (
    r"(?:fluent|fluency|fluently|native|business[\s-]level|professional[\s-]level|"
    r"proficient|proficiency|excellent|strong|advanced|full\s+professional|"
    r"written\s+and\s+(?:spoken|verbal)|spoken\s+and\s+written|"
    r"(?:c1|c2|b2)(?:\s+level)?)"
)


def _norm(names: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for n in names or []:
        key = str(n).strip().casefold()
        if not key:
            continue
        for lang, aliases in LANG_NAMES.items():
            if key == lang or key in aliases:
                out.add(lang)
        out.add(key)
    out.add("english")
    return out


def posting_language(text: str) -> str:
    """'english' or the language the posting is mainly written in ('' if too short)."""
    t = (text or "")[:4000]
    for lang, rx in _SCRIPT.items():
        hits = len(rx.findall(t))
        if hits >= 15 and hits > len(re.findall(r"[A-Za-z]", t)) * 0.15:
            return lang
    words = re.findall(r"[a-zà-öø-ÿąćęłńśźżčěřšůžõ]+", t.casefold())
    if len(words) < 25:
        return ""
    scores = {lang: sum(1 for w in words if w in stop) for lang, stop in _STOP.items()}
    best = max(scores, key=scores.get)
    eng = scores["english"]
    if best != "english" and scores[best] >= 8 and scores[best] > eng * 1.5:
        # Nordic languages share many words; report the closest one
        return best
    return "english"


def required_languages(text: str) -> list[str]:
    """Languages an (English) posting says are required, ignoring 'nice to have'."""
    t = text or ""
    found: list[str] = []
    for lang, aliases in LANG_NAMES.items():
        alt = "|".join(re.escape(a) for a in aliases)
        pats = [
            rf"{_HARD_BEFORE}\s+(?:in\s+)?(?:{alt})\b",
            rf"\b(?:{alt})\s*(?:\(\s*(?:c1|c2|b2)[^)]*\)\s*)?{_HARD_AFTER}",
            rf"\b(?:{alt})[\s-]+speak(?:er|ing)\b(?!\s+(?:market|countr|region|client|customer|team|part|area|europe|world|audience|community|user))",
            rf"\b(?:speak|write)\s+(?:fluent\s+)?(?:{alt})\b",
            rf"\bmust\s+(?:be\s+able\s+to\s+)?(?:speak|write|communicate\s+in)\s+(?:fluent\s+)?(?:{alt})\b",
        ]
        if lang == "german":
            pats.append(r"(?i)\b(fließend(?:e)?\s+deutsch|sehr\s+gute\s+deutschkenntnisse|deutsch\s+(?:auf\s+)?(?:c1|c2|muttersprach))")
        for p in pats:
            for m in re.finditer(p, t, re.I):
                window = t[max(0, m.start() - 60): m.end() + 60]
                if _SOFT.search(window):
                    continue
                found.append(lang)
                break
            if lang in found:
                break
    return found


def language_drop_reason(text: str, spoken: Iterable[str] | None = None) -> str:
    """'' to keep, else why the listing needs a language the user doesn't speak."""
    ok = _norm(spoken or [])
    lang = posting_language(text)
    if lang and lang not in ok:
        return f"posting_in_{lang}"
    for req in required_languages(text):
        if req not in ok:
            return f"requires_{req}"
    return ""
