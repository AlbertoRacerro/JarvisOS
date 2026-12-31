"""Finding entries: structured filters first, then keyword ranking with synonyms in English and Italian.

No embedding model. The filters (what is wanted, geometry, regime) are read from the request with phrase patterns after a
light typo correction against the vocabulary of the library; an entry must satisfy every filter the request names. The
filter decides what is shown, not a number: everything that applies is listed (one line each, best first). A request
that matches a whole large branch gets the sub-branches with counts instead, and anything not shown is counted.
"""

from __future__ import annotations

import difflib
import math
import re
import unicodedata
from functools import lru_cache
from typing import Any

from . import registry

REGIME_ONLY_NAME = 3.0  # lexical score that says a request names something besides a regime
BROAD = 24  # more matching entries than this: show the branches, with counts, instead of one line each
STOPWORDS = frozenset(
    "a an the of for in on at to is are be it its and or with without from by as per how do does what which can i we "
    "you my me our this that there them these those need want find calculate compute give show get please "
    "il lo la i gli le un uno una di da del dello della dei degli delle in su per con senza tra fra e o ed che "
    "come cosa quale quali mi ci vorrei voglio devo posso serve servono calcolare calcola calcolo trovare trova "
    "trovami dammi fammi fai dimmi sapere nel nella nei nelle sul sulla sui sulle al alla ai alle ho ha hanno "
    "sono questo questa questi queste quello quella piu poi allora ecco cioe tipo diciamo praticamente".split())

FACET_PATTERNS: dict[str, dict[str, str]] = {
    "quantity": {
        "friction-factor": r"fattor\w* d\w* attrit|friction factor|\battrit|\bfriction|colebrook|haaland|moody|darcy|fanning|swamee|blasius|mcadams|nikuradse",
        "pressure-drop": r"perdit\w* d\w* (carico|pression)|pressure (drop|loss)|caduta d\w* pression|head loss|delta ?p\b|\bdp\b|cadut\w* d\w* pression|perdit\w* (continue|distribuit)|pressure losses",
        "loss-coefficient": r"minor loss|perdit\w* (concentrat|localizzat)|loss coefficient|coefficient\w* d\w* perdit|valvol|raccord|\bfitting|gomit|\bbend|elbow|curva a|restringiment|contraction|allargament|espansion|expansion|imbocc|entrance|sbocc|\bexit\b|riduzion\w* d\w* sezion|variazion\w* d\w* sezion",
        "nusselt": r"nusselt|scambio termic|heat transfer|coefficient\w* d\w* (scambio|film|convezion)|convezion|convection|\bhtc\b|film coefficient|riscald|raffredd|\bheating|\bcooling|scambiat|trasferimento di calore",
        "entry-length": r"lunghezza d\w* (ingresso|imbocco|sviluppo)|entry length|entrance length|entrance region|sviluppo (idrodinamico|termico)|fully developed|completamente sviluppat|hydrodynamic|developing|tratto d\w* (ingresso|imbocco)",
        "dimensionless": r"reynolds|prandtl|graetz|dean number|numero di (reynolds|prandtl|graetz|dean)|\bdean\b|adimension|dimensionless",
        "npsh": r"npsh|cavitaz|cavitat|aspirazion|\bsuction|battente|prevalenza netta",
        "vapour-pressure": r"pression\w* d\w* vapor|tension\w* d\w* vapor|vapou?r pressure|antoine|saturazion|saturation|ebollizion|boiling",
        "deflection": r"\bfreccia|deflection|inflession|deflession|abbassament|\bflessione|\bsag\b",
        "stress": r"tension\w* (di |da )?flession|bending stress|\bstress\b|sforz|sollecitazion|\bsigma\b|navier",
        "section-property": r"momento d\w* inerzia|second moment|moment of inertia|modulo di resistenza|section modulus|\binerzia",
        "agitator-power": r"potenza (di |dell\w* )?(agitaz|miscel|girante)|agitat|miscelat|mixer|stirred|\bmixing|rushton|power number|numero di potenza|girante|impeller|mescolat|turbina",
        "jacket": r"camicia|jacket|mantello",
        "heat-duty": r"temperatur\w* d\w* uscita|outlet temp|exit temp|temperatura finale|potenza termica|heat duty|\bduty\b|bilancio (di )?(energia|entalpic)|energy balance|\bntu\b|quanto (si )?(scald|riscald)|scalda|isoterm|how (hot|warm)|leaving|\bleaves\b|\besce\b|escono|in uscita",
        "fouling": r"foul|sporc|incrostaz|\bdeposit",
        "transition": r"critical reynolds|reynolds critic|transition reynolds|reynolds di transizione|passaggio a turbolen|diventa turbolen|become\w* turbulent",
        "pump-power": r"\bpomp|\bpump|prevalenz|\bhead\b|rendiment\w* (della |di )?pomp",
        "affinity": r"affinit|similitudin|similarity law|scaling law|leggi di scala",
        "cavitation": r"cavitaz|cavitat|\bthoma\b",
        "sherwood": r"sherwood|mass transfer coeff|coefficient\w* d\w* trasferimento d\w* (materia|massa)|trasferimento di (materia|massa)|scambio di materia|\bsh\b",
        "drag": r"\bdrag (force|coeff)|forza di resistenza|coefficiente di resistenza",
    },
    "geometry": {
        "helical-coil": r"serpentin|coiled (tube|pipe)|helical(ly)? coil|elicoidal|helic|spiral|tubo curvo|tubazione curva|curved (pipe|tube)",
        "wire-coil": r"\bmoll[ae]\b|\bspring|filo elicoidal|elicoid\w* di filo|wire[- ]?coil|coil insert|helical wire|wire insert|inserto a filo|inserto elicoidal",
        "twisted-tape": r"nastro|twisted|\btape|ritorto|\btorto|swirl",
        "beam": r"\btrave|\bbeam|mensola|cantilever|appoggiat|supported|incastrat",
        "external-cylinder": r"horizontal cylinder|cilindro orizzontale|crossflow|cross flow|flusso trasversale|single cylinder|cilindro singolo|cilindro in flusso|cylinder in",
        "flat-plate": r"flat plate|\bplate\b|\blastr|\bpiastr|vertical wall|parete verticale",
        "sphere": r"^(?=.*(nusselt|sherwood|heat transfer|mass transfer|convection|convezione|scambio termic|trasferimento))(?=.*(\bspher|\bsfer))",
        "annulus": r"^(?=.*(nusselt|sherwood|heat transfer|mass transfer|conduction|diffusion|conduzione))(?=.*(\bannul|\banello|intercapedin))",
        "conduction-limit": r"conduction only|pure conduction|diffusion only|conduction limit|conduzione pura|sola conduzione|long[- ]term|lungo termine",
        "t-junction": r"\bt[- ]?junction|\btees?\b|giunzione a t|derivazione a t|raccordo a t",
        "orifice": r"\borific|\borifizi|diaframma",
        "stirred-tank": r"^(?!.*(pomp|pump))(?=.*(stirred|agitat|\bimpeller|\bgirant|miscelator|\bmixer|\bmixing|mescolat|rushton|miscelazion|\bblend)).*",
    },
    "regime": {
        "laminar": r"laminar",
        "turbulent": r"turbolen|turbulen",
    },
}
SPECIAL_GEOMETRIES = ("helical-coil", "twisted-tape", "wire-coil", "external-cylinder", "flat-plate", "stirred-tank", "sphere", "annulus",
                      "conduction-limit", "t-junction", "orifice")
GEOMETRY_NAMES = {"helical-coil": "helically coiled tube", "twisted-tape": "twisted tape", "wire-coil": "wire coil",
                  "beam": "beam", "circular-tube": "circular tube", "fin": "fin",
                  "external-cylinder": "cylinder in crossflow or in natural convection", "flat-plate": "flat plate",
                  "stirred-tank": "stirred vessel", "sphere": "sphere", "annulus": "annulus", "conduction-limit": "conduction or diffusion only, transient",
                  "t-junction": "T-junction", "orifice": "orifice"}
# Words that alone do not say which insert is meant: both groups are shown, and the answer says so.
AMBIGUOUS = {"coil": ("wire-coil", "helical-coil"), "insert": ("twisted-tape", "wire-coil")}
AMBIGUOUS_PATTERNS = {"coil": r"\bcoil|\bcoils\b", "insert": r"\binsert|\binserto|\binserti"}  # an entry for these is offered only when the request names it
ANY = "any"
# Words of a request that the docstrings of the packages say differently. Italian engineering words and a few English
# synonyms; each stands for a word of the docstrings, never for an entry.
SAME_AS = {
    "sfera": "sphere", "sfere": "sphere", "sferico": "sphere", "cilindro": "cylinder", "cilindri": "cylinder",
    "letto": "bed", "impaccato": "packed", "impaccati": "packed", "riempimento": "packing", "lato": "side",
    "mantello": "shell tube bank bundle", "shell": "tube bank bundle", "particella": "particle", "particelle": "particle",
    "velocita": "velocity", "terminale": "terminal", "bifase": "two phase", "bolla": "bubble", "bolle": "bubble",
    "colonna": "column", "holdup": "void fraction voidage", "ritenzione": "void fraction", "valvola": "valve",
    "orifizio": "orifice", "diaframma": "orifice", "conducibilita": "conductivity", "conduzione": "conduction",
    "transitorio": "transient unsteady", "transiente": "transient unsteady", "convezione": "convection",
    "naturale": "natural free", "forzata": "forced", "trasferimento": "transfer", "scambio": "heat transfer",
    "termico": "heat", "massa": "mass", "scambiatore": "exchanger", "tubo": "tube pipe", "tubi": "tube pipe",
    "fascio": "bank bundle", "ebollizione": "boiling", "condensazione": "condensation", "miscelatore": "mixer",
    "agitatore": "mixer impeller", "densita": "density", "viscosita": "viscosity", "portata": "flow rate",
    "ugello": "nozzle", "pompa": "pump", "torre": "tower", "vuoto": "void", "frazione": "fraction", "strato": "layer",
    "lastra": "plate", "piastra": "plate", "alette": "fin", "aletta": "fin", "irraggiamento": "radiation",
    "sedimentazione": "settling", "fluidizzato": "fluidized", "filtro": "filter", "sicurezza": "relief safety",
    "rugosita": "roughness", "diametro": "diameter", "lunghezza": "length", "spessore": "thickness",
    "resistenza": "drag resistance", "trascinamento": "drag", "gas": "gas", "liquido": "liquid", "solido": "solid",
    "controcorrente": "countercurrent counterflow", "equicorrente": "cocurrent parallel", "nucleata": "nucleate", "goccia": "droplet",
    "gocce": "droplet", "compressione": "compression", "metanodotto": "pipeline gas", "gasdotto": "pipeline gas",
}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text).lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9\s]+", " ", text.replace("'", " "))


def stem(token: str) -> str:
    if len(token) > 5 and token.endswith(("zione", "zioni")):
        return token[:-5]
    if len(token) > 4 and token.endswith(("ing", "ies")):
        token = token[:-3]
    elif len(token) > 3 and token.endswith("es"):
        token = token[:-2]
    elif len(token) > 3 and token.endswith("s"):
        token = token[:-1]
    if len(token) > 4 and token[-1] in "aeio":
        token = token[:-1]
    if len(token) > 4 and token[-1] in "aeio":
        token = token[:-1]
    return token


def tokens(text: str) -> list[str]:
    return [stem(t) for t in normalize(text).split() if t and t not in STOPWORDS and not t.isdigit() and len(t) > 1]


SAME_AS_WORDS = frozenset(normalize(word) for word in SAME_AS)  # known words: the typo correction leaves them alone
SAME_AS = {stem(normalize(word)): meaning for word, meaning in SAME_AS.items()}  # keyed by stems, like the request's tokens


def entry_text(entry: dict[str, Any]) -> str:
    gives = " ".join(f"{item['name']} {item['what']}" for item in entry.get("gives", []))
    parts = [entry["title"], entry["title"], str(entry.get("words_en", "")), str(entry.get("words_it", "")),
             entry["id"].replace("-", " "), gives, entry.get("branch", "").replace("/", " ").replace("-", " ")]
    return " ".join(parts)


class Index:
    """Everything the ranking needs, built once from the catalog."""

    def __init__(self, catalog: registry.Catalog) -> None:
        self.catalog = catalog
        self.bags: dict[str, set[str]] = {}
        self.title_bags: dict[str, set[str]] = {}
        self.df: dict[str, int] = {}
        self.pkg_bags: dict[str, set[str]] = {}  # entries read from package docstrings (their weights use the curated document frequencies)
        self.pkg_titles: dict[str, set[str]] = {}
        self.pkg_regimes: dict[str, set[str]] = {}
        self.pkg_names: dict[str, set[str]] = {}  # the words of the function's own name
        self.pkg_notes: dict[str, set[str]] = {}  # the words of its whole docstring
        self.note_words: set[str] = set()  # right words that only a docstring uses: not typing mistakes
        for item_id, item in catalog.entries.items():
            if item["level"] == "package":
                bag = set(tokens(entry_text(item)))
                self.pkg_bags[item_id] = bag
                self.pkg_titles[item_id] = set(tokens(item["title"]))
                name = set(normalize(item_id.rsplit(".", 1)[-1].replace("_", " ")).split())
                self.pkg_names[item_id] = name if any(len(w) > 2 for w in name) and not name & STOPWORDS else set()
                self.pkg_notes[item_id] = bag | set(tokens(item["pitfalls"]))
                self.note_words.update(normalize(" ".join([item["pitfalls"], *(ref["title"] for ref in item["source"])])).split())
                self.pkg_regimes[item_id] = set(read_filters(normalize(item["title"])).get("regime", []))
        for item_id, item in {**catalog.entries, **catalog.problems}.items():
            if item_id in self.pkg_bags:
                continue
            bag = set(tokens(entry_text(item) if item_id in catalog.entries else problem_text(item)))
            self.bags[item_id] = bag
            self.title_bags[item_id] = set(tokens(item["title"]))
            for token in bag:
                self.df[token] = self.df.get(token, 0) + 1
        facet_words = [w for patterns in FACET_PATTERNS.values() for p in patterns.values()
                       for w in re.findall(r"[a-z]{5,}", p)]
        self.vocabulary = sorted(set(self.df) | {stem(w) for w in facet_words})
        self.raw_vocabulary = sorted({w for item in {**catalog.entries, **catalog.problems}.values()
                                      for w in normalize(entry_text(item) if "equation" in item else problem_text(item)).split()
                                      if len(w) > 3} | set(facet_words) | SAME_AS_WORDS)
        self.total = max(len(self.bags), 1)

    def idf(self, token: str) -> float:
        return math.log(1.0 + self.total / (1 + self.df.get(token, 0)))


def problem_text(problem: dict[str, Any]) -> str:
    return " ".join([problem["title"], problem["title"], str(problem.get("words_en", "")), str(problem.get("words_it", "")),
                     problem["id"].replace("-", " ")])


@lru_cache(maxsize=1)
def index() -> Index:
    return Index(registry.load())


def correct_typos(text: str, idx: Index) -> tuple[str, list[str]]:
    """Replace a word that is not in the vocabulary by its nearest word, only for words of 5+ letters. Ratio above
    0.8: one letter changed in a word of five (0.8) is as often another word ("drift" and "draft") as a mistake."""
    fixed, changes = [], []
    known = set(idx.raw_vocabulary) | idx.note_words
    for word in normalize(text).split():
        if len(word) >= 5 and word not in known and word not in STOPWORDS and not word.isdigit():
            near = difflib.get_close_matches(word, idx.raw_vocabulary, n=1, cutoff=0.81)
            if near:
                changes.append(f"{word}->{near[0]}")
                word = near[0]
        fixed.append(word)
    return " ".join(fixed), changes


def read_filters(text: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for facet, patterns in FACET_PATTERNS.items():
        for value, pattern in patterns.items():
            if re.search(pattern, text):
                found.setdefault(facet, []).append(value)
    geometry = found.get("geometry", [])
    if "wire-coil" in geometry and "helical-coil" in geometry and not re.search(r"serpentin|coiled (tube|pipe)|helical(ly)? coil", text):
        geometry.remove("helical-coil")  # "filo elicoidale" is the wire, not a coiled tube
    ambiguous = []
    if not geometry:
        for word, values in AMBIGUOUS.items():
            if re.search(AMBIGUOUS_PATTERNS[word], text):
                geometry.extend(v for v in values if v not in geometry)
                ambiguous.append(word)
        if geometry:
            found["geometry"] = geometry
    if ambiguous:
        found["_ambiguous"] = ambiguous
    if "transition" in found.get("quantity", []):
        found.pop("regime", None)  # "when does it become turbulent" names the regime it asks about, not one it wants
    return found


def satisfies(entry: dict[str, Any], wanted: dict[str, list[str]], special_ok: bool = False) -> bool:
    for facet, values in wanted.items():
        have = registry.facet_values(entry, facet)
        if facet == "regime":
            if not have or not (ANY in have or set(values) & set(have)):
                return False
        elif not set(values) & set(have):
            return False
    if not special_ok and not set(registry.facet_values(entry, "geometry")) & set(SPECIAL_GEOMETRIES) <= set(wanted.get("geometry", [])):
        return False
    return True


def not_listed(catalog: registry.Catalog, wanted: dict[str, list[str]], listed: set[str]) -> list[str]:
    """One line per reason for entries that give the wanted quantity but were left out by a facet read from the request,
    so that a wrongly read word cannot hide the right formula."""
    if "quantity" not in wanted:
        return []
    quantity_only = {"quantity": wanted["quantity"]}
    by_geometry: dict[str, int] = {}
    by_regime: dict[str, int] = {}
    for entry_id, entry in catalog.entries.items():
        if entry_id in listed or not satisfies(entry, quantity_only, special_ok=True):
            continue
        geometries = set(registry.facet_values(entry, "geometry")) & set(SPECIAL_GEOMETRIES)
        if geometries and not geometries <= set(wanted.get("geometry", [])):
            for name in sorted(geometries):
                by_geometry[name] = by_geometry.get(name, 0) + 1
        elif satisfies(entry, {k: v for k, v in wanted.items() if k != "regime"}):
            for value in registry.facet_values(entry, "regime"):
                by_regime[value] = by_regime.get(value, 0) + 1
        else:
            for value in registry.facet_values(entry, "geometry"):
                if value not in wanted.get("geometry", []):
                    by_geometry[value] = by_geometry.get(value, 0) + 1
    lines = []
    if by_geometry:
        names = ", ".join(f"{GEOMETRY_NAMES.get(g, g)} ({n})" for g, n in sorted(by_geometry.items()))
        lines.append(f"not listed because the request does not name them: {names}")
    if by_regime:
        names = ", ".join(f"{r} ({n})" for r, n in sorted(by_regime.items()))
        lines.append(f"not listed because the request names regime {'/'.join(wanted.get('regime', []))}: {names}")
    return lines


def lexical(idx: Index, item_id: str, query_tokens: list[str]) -> float:
    bag, title = idx.bags[item_id], idx.title_bags[item_id]
    return sum(idx.idf(t) * (1.5 if t in title else 1.0) for t in set(query_tokens) if t in bag)


def _phrase(pattern: str, text: str) -> list[str]:
    """The whole words of the request that the pattern read ("mass transfer coeff" reads "coefficient" too)."""
    found = re.search(pattern, text)
    if not found or not found.group(0):
        return []
    return tokens(" ".join(w.group(0) for w in re.finditer(r"\S+", text) if w.start() < found.end() and w.end() > found.start()))


def package_scores(idx: Index, text: str, wanted: dict[str, list[str]]) -> tuple[dict[str, float], list[str]]:
    """Package entries that answer the words of the request. They carry no facets, so words alone decide. The request is
    cut into word groups: each word of the request, with what SAME_AS says the docstrings call it, and each word of a
    quantity the filters understood in either language, which the request's own phrase for it covers as well ("nucleate
    boiling" is covered by boiling, whatever the filter calls it). An entry needs 60 % of the groups, at least two when there
    are two or more, and a regime the request names must not contradict the entry's; a function whose own name is in the
    request always answers. They are listed after the curated entries, never among them. The second value names, best first,
    the others that share a word with the request or whose notes hold its words: nothing the words touch is hidden."""
    if not idx.pkg_bags:
        return {}, []
    explained: set[str] = set()
    facets: list[tuple[list[str], list[set[str]]]] = []
    for facet, values in wanted.items():
        for value in values:
            phrase = _phrase(FACET_PATTERNS[facet][value], text)
            explained.update(phrase)
            facets.append((tokens(value.replace("-", " ")), [{t, *tokens(SAME_AS.get(t, ""))} for t in phrase]))
    groups = [{t, *tokens(SAME_AS.get(t, ""))} for t in dict.fromkeys(tokens(text)) if t not in explained]
    named: set[str] = set().union(*groups)
    facets = [([t for t in dict.fromkeys(words) if t not in named], phrase) for words, phrase in facets]
    weights = [min(len(words), len(phrase)) if phrase else len(words) for words, phrase in facets]
    size = len(groups) + sum(weights)
    need = max(min(2, size), math.ceil(0.6 * size))
    said = {w for w in normalize(text).split() if stem(w) not in explained}  # "boiling" read as a quantity is not the function Boiling

    def covered(bag: set[str]) -> list[set[str]]:
        hit = [g & bag for g in groups if g & bag]
        for (words, phrase), weight in zip(facets, weights, strict=True):
            there = [{t} for t in words if t in bag]
            if phrase and all(g & bag for g in phrase):
                hit += [set().union(*(g & bag for g in phrase))] * weight
            elif there:
                hit += there[: weight * len(there) // len(words)]  # "pressure" alone is not a vapour pressure
        return hit

    found: dict[str, float] = {}
    weaker: dict[str, float] = {}
    for item_id, bag in idx.pkg_bags.items():
        hit = covered(bag)
        by_name = bool(idx.pkg_names[item_id]) and idx.pkg_names[item_id] <= said
        in_notes = covered(idx.pkg_notes[item_id])
        if not hit and not by_name and len(in_notes) < max(need, 1):
            continue
        regimes, title = idx.pkg_regimes[item_id], idx.pkg_titles[item_id]
        away = len(hit) < need or (wanted.get("regime") and regimes and not regimes & set(wanted["regime"]))
        score = sum(max(idx.idf(t) * (1.5 if t in title else 1.0) for t in g) for g in hit or in_notes)  # the curated scale
        if by_name:
            found[item_id] = score + 10.0  # the user said which one
        else:
            (weaker if away else found)[item_id] = score + (0.0 if hit else -10.0)
    return found, sorted(weaker, key=lambda k: (-weaker[k], k))


def facet_only_query(query_tokens: list[str], text: str, wanted: dict[str, list[str]]) -> bool:
    return bool(wanted)


def match(q: str, *, known_re: float | None = None) -> dict[str, Any]:
    """Entries and problem types that apply to the request, best first, with how the request was read."""
    idx = index()
    text, typos = correct_typos(q, idx)
    wanted = read_filters(text)
    ambiguous = wanted.pop("_ambiguous", [])
    query_tokens = tokens(text)
    scores: dict[str, float] = {}
    words: dict[str, float] = {}
    for entry_id, entry in idx.catalog.entries.items():
        if entry_id in idx.pkg_bags:
            continue
        score = lexical(idx, entry_id, query_tokens)
        if wanted:
            if not satisfies(entry, wanted):
                continue
            words[entry_id] = score
            score += 1.0
        else:
            if score <= 0:
                continue
            score += 0.0
        scores[entry_id] = score
    weak_curated = [] if wanted else sorted(scores, key=lambda k: (-scores[k], k))
    if not wanted and scores:
        top = max(scores.values())
        floor = max(1.2, 0.45 * top)
        scores = {k: v for k, v in scores.items() if v >= floor}
        if len(set(query_tokens)) >= 3:
            # a request of three words or more: an entry that has only one of them ("melting point of aluminium" and
            # "point", "terminal velocity of a sphere" and "sphere") is not an answer; half of the words are needed
            scores = {k: v for k, v in scores.items() if 2 * len(set(query_tokens) & idx.bags[k]) >= len(set(query_tokens))}
    if wanted and set(wanted) <= {"regime"} and words:
        # a regime alone ("turbulent") lists nothing by itself: when the request also names something (a method, a
        # person), the regime only narrows the entries that answer those words, as without a regime
        best = max(words.values())
        if best >= REGIME_ONLY_NAME:
            scores = {k: v for k, v in scores.items() if words[k] >= max(1.2, 0.45 * best)}
    left = [k for k in weak_curated if k not in scores]
    strong, weaker = package_scores(idx, text, wanted)
    scores.update(strong)
    if known_re is not None:
        for entry_id in scores:
            for item in idx.catalog.entries[entry_id].get("ranges", []):
                if item["on"] == "Re" and (item.get("min", -1e99) <= known_re <= item.get("max", 1e99)):
                    scores[entry_id] += 0.5
    ordered = sorted(scores, key=lambda k: (k in idx.pkg_bags, -scores[k], k))  # curated entries first, then the packages
    problems = []
    for problem_id, problem in idx.catalog.problems.items():
        hit = lexical(idx, problem_id, query_tokens)
        if hit >= 3.0 or (wanted and set(problem.get("formulas", [])) & set(scores) and hit >= 1.5):
            problems.append((hit, problem_id))
    problems.sort(key=lambda item: (-item[0], item[1]))
    return {"ids": ordered, "ambiguous": ambiguous, "catalog": idx.catalog, "problems": [p for _, p in problems], "filters": wanted, "typos": typos,
            "tokens": query_tokens, "weaker": [*left, *weaker]}


def branch_counts(ids: list[str], name_them: bool = False) -> list[dict[str, Any]]:
    """Branches with how many of ``ids`` (best first) are in each; ``name_them`` lists the ids too, so that a name the
    reader knows (Ergun, Lockhart-Martinelli) can be opened without a second search."""
    counts: dict[str, list[str]] = {}
    for entry_id in ids:
        counts.setdefault(registry.load().entries[entry_id]["branch"], []).append(entry_id)
    rows = [{"branch": b, "entries": len(found), **({"ids": found} if name_them else {})} for b, found in counts.items()]
    return sorted(rows, key=lambda row: (-row["entries"], row["branch"]))


def suggest(text: str) -> dict[str, Any]:
    """Branches and problem types that match a user message; ``{}`` when nothing does. No model, no unit library."""
    idx = index()
    fixed, _ = correct_typos(text, idx)
    found = match(fixed)
    found["ids"] = [i for i in found["ids"] if i not in idx.pkg_bags]  # a pointer in a chat points at curated entries only
    if not found["filters"]:
        # without a structured hint, a single weak word must not trigger: ask for two stems on one entry
        wanted_stems = set(found["tokens"])
        strong = [i for i in found["ids"] if lexical(idx, i, found["tokens"]) >= 2.4
                  and (len(wanted_stems & idx.bags[i]) >= 2 or wanted_stems & idx.title_bags[i])]
        found["ids"] = strong
    if not found["ids"] and not found["problems"]:
        return {}
    catalog = registry.load()
    return {
        "branches": [{**row, "line": catalog.entries[next(i for i in found["ids"] if catalog.entries[i]["branch"] == row["branch"])]["branch_title"],
                      "open": f"jarvis_formulas branch={row['branch']}"} for row in branch_counts(found["ids"])],
        "problems": [{"id": p, "title": catalog.problems[p]["title"], "open": f"jarvis_formulas id={p}"}
                     for p in found["problems"]],
    }


def browse(branch: str = "") -> dict[str, Any]:
    """Sub-branches with counts, or entry titles when the branch holds entries directly."""
    catalog = registry.load()
    prefix = branch.strip("/ ")
    items = [*(("entry", e) for e in catalog.entries.values()), *(("problem", p) for p in catalog.problems.values())]
    here = [(kind, e) for kind, e in items if e["path"].rsplit("/", 1)[0] == prefix]
    below: dict[str, int] = {}
    for _, e in items:
        parent = e["path"].rsplit("/", 1)[0]
        if prefix == "" or parent == prefix or parent.startswith(prefix + "/"):
            rest = parent[len(prefix):].strip("/") if prefix else parent
            if rest:
                below[rest.split("/")[0]] = below.get(rest.split("/")[0], 0) + 1
    out: dict[str, Any] = {"branch": prefix or "(root)",
                           "sub_branches": [{"name": n, "entries": c} for n, c in sorted(below.items())]}
    if here:
        out["entries"] = [{"id": e["id"], "title": e["title"], "kind": kind,
                           **({"level": e["level"]} if kind == "entry" else {})} for kind, e in here]
    if not prefix:
        out["planned_empty_branches"] = list(registry.PLANNED_BRANCHES)
    if not here and not below:
        out["error"] = "no such branch"
    return out
