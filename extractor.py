"""
Core Parent Name Extractor engine.

Implements purely local, deterministic extraction and grouping of parent company
names from freight forwarder / logistics agent strings using:
1. Normalization (uppercase, ASCII accent folding, UE/U variant key, special chars -> spaces)
2. Noise removal for matching (legal suffixes, branch/division words, trailing geography)
3. Word-prefix tree family discovery (1-3 words, shortest distinctive prefix)
4. Generic & geography prefix extension rules
5. RapidFuzz token-based fuzzy merging on the brand part only
6. Standalone vs Needs Review classification (generic/geo 1st word, ties, 80-90 fuzzy)
7. Output cleaning & suffix inclusion mode (Never / Auto / Always)
8. Optional Master Group List reference corpus matching (group names + known members)
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
from rapidfuzz import fuzz


DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent / "config"

STATUS_MATCHED_MASTER = "Matched to master"
STATUS_MATCHED_AUTO_CREATED = "Matched to auto-created group"
STATUS_FAMILY_FOUND = "Family found"
STATUS_STANDALONE = "Standalone"
STATUS_NEEDS_REVIEW = "Needs Review"

SOURCE_MASTER = "Master"
SOURCE_AUTO_CREATED = "Auto-created"

FUZZY_REVIEW_FLOOR = 80.0

# Unambiguous single/multi-word legal suffixes that can safely be stripped even when
# followed by city/branch words (position >= 1). Short ambiguous tokens like CO, SA, AS
# are only peeled from the right end unless part of a multi-word phrase like CO LTD.
UNAMBIGUOUS_MID_LEGAL = {
    ("CO", "LTD"),
    ("CO", "LIMITED"),
    ("PVT", "LTD"),
    ("PRIVATE", "LIMITED"),
    ("PTY", "LTD"),
    ("SDN", "BHD"),
    ("SP", "Z", "OO"),
    ("SP", "Z", "O", "O"),
    ("P", "Z", "OO"),
    ("P", "Z", "O", "O"),
    ("SPOL", "SRO"),
    ("SPOL", "S", "R", "O"),
    ("GES", "MBH"),
    ("GES", "M", "B", "H"),
    ("GESELLSCHAFT", "MBH"),
    ("GESELLSCHAFT", "M", "B", "H"),
    ("S", "R", "L"),
    ("S", "P", "A"),
    ("S", "R", "O"),
    ("D", "O", "O"),
    ("B", "V"),
    ("N", "V"),
    ("K", "K"),
    ("S", "M", "S", "A"),
    ("SA", "DE", "CV"),
    ("S", "A", "DE", "C", "V"),
    ("LTD",),
    ("LIMITED",),
    ("GMBH",),
    ("LLC",),
    ("LLP",),
    ("INC",),
    ("INCORPORATED",),
    ("CORP",),
    ("CORPORATION",),
    ("PVT",),
    ("PRIVATE",),
    ("PTE",),
    ("PTY",),
    ("EOOD",),
    ("DOO",),
    ("DOOEL",),
    ("KFT",),
    ("SARL",),
    ("LTDA",),
    ("LIMITADA",),
    ("DMCC",),
    ("OHG",),
    ("PLC",),
    ("MMC",),
    ("SRL",),
    ("SPA",),
}

EXTRA_CHAR_MAP = str.maketrans({
    "ß": "SS",
    "ẞ": "SS",
    "Ø": "O",
    "ø": "O",
    "Ł": "L",
    "ł": "L",
    "Đ": "D",
    "đ": "D",
    "Æ": "AE",
    "æ": "AE",
    "Œ": "OE",
    "œ": "OE",
})

TOKEN_MATCH_ALIASES = {
    "INTL": "INTERNATIONAL",
    "INTERNASIONAL": "INTERNATIONAL",
    "LOGISTIK": "LOGISTICS",
    "LOJISTIK": "LOGISTICS",
    "LOGISTIC": "LOGISTICS",
}

NON_ALNUM_RE = re.compile(r"[^A-Z0-9]+")
PARENS_RE = re.compile(r"\(([^)]*)\)|\[([^\]]*)\]")


def _clean_phrase(raw: str) -> tuple[str, ...]:
    """Normalize a config file entry into a tuple of uppercase ASCII tokens."""
    text = raw.strip().translate(EXTRA_CHAR_MAP)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = NON_ALNUM_RE.sub(" ", text.upper()).strip()
    if not text:
        return ()
    return tuple(text.split())


def load_word_list(path: Path) -> set[tuple[str, ...]]:
    """Load an editable config file into a set of normalized token tuples."""
    if not path.exists():
        return set()
    entries: set[tuple[str, ...]] = set()
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            tokens = _clean_phrase(line)
            if tokens:
                entries.add(tokens)
    return entries


def read_config_texts(config_dir: Path | None = None) -> dict[str, str]:
    """Return raw text contents of the 4 config files for UI viewing/editing."""
    cfg_dir = config_dir or DEFAULT_CONFIG_DIR
    names = {
        "legal_suffixes": "legal_suffixes.txt",
        "branch_words": "branch_words.txt",
        "geography": "geography.txt",
        "generic_words": "generic_words.txt",
    }
    result: dict[str, str] = {}
    for key, filename in names.items():
        p = cfg_dir / filename
        result[key] = p.read_text(encoding="utf-8") if p.exists() else ""
    return result


@dataclass
class ExtractorConfig:
    legal_suffixes: set[tuple[str, ...]] = field(default_factory=set)
    branch_words: set[tuple[str, ...]] = field(default_factory=set)
    geography: set[tuple[str, ...]] = field(default_factory=set)
    generic_words: set[tuple[str, ...]] = field(default_factory=set)
    fuzzy_threshold: int = 90
    min_family_size: int = 2
    suffix_mode: str = "Never"  # "Never", "Auto", "Always"

    @classmethod
    def from_dir(
        cls,
        config_dir: Path | None = None,
        fuzzy_threshold: int = 90,
        min_family_size: int = 2,
        suffix_mode: str = "Never",
        overrides: dict[str, str] | None = None,
    ) -> "ExtractorConfig":
        cfg_dir = config_dir or DEFAULT_CONFIG_DIR
        if overrides:
            def parse_text(txt: str) -> set[tuple[str, ...]]:
                items: set[tuple[str, ...]] = set()
                for line in txt.splitlines():
                    line = line.split("#", 1)[0].strip()
                    if line:
                        toks = _clean_phrase(line)
                        if toks:
                            items.add(toks)
                return items

            legal = parse_text(overrides["legal_suffixes"]) if "legal_suffixes" in overrides else load_word_list(cfg_dir / "legal_suffixes.txt")
            branch = parse_text(overrides["branch_words"]) if "branch_words" in overrides else load_word_list(cfg_dir / "branch_words.txt")
            geo = parse_text(overrides["geography"]) if "geography" in overrides else load_word_list(cfg_dir / "geography.txt")
            generic = parse_text(overrides["generic_words"]) if "generic_words" in overrides else load_word_list(cfg_dir / "generic_words.txt")
        else:
            legal = load_word_list(cfg_dir / "legal_suffixes.txt")
            branch = load_word_list(cfg_dir / "branch_words.txt")
            geo = load_word_list(cfg_dir / "geography.txt")
            generic = load_word_list(cfg_dir / "generic_words.txt")

        mode = suffix_mode if suffix_mode in {"Never", "Auto", "Always"} else "Never"
        return cls(
            legal_suffixes=legal,
            branch_words=branch,
            geography=geo,
            generic_words=generic,
            fuzzy_threshold=max(50, min(100, int(fuzzy_threshold))),
            min_family_size=max(2, int(min_family_size)),
            suffix_mode=mode,
        )

    def _expand_ue_variants(self, phrases: set[tuple[str, ...]]) -> set[tuple[str, ...]]:
        out = set(phrases)
        for ph in phrases:
            out.add(tuple(t.replace("UE", "U") for t in ph))
        return out

    def __post_init__(self) -> None:
        self.legal_match = self._expand_ue_variants(self.legal_suffixes)
        self.branch_match = self._expand_ue_variants(self.branch_words)
        self.geo_match = self._expand_ue_variants(self.geography)
        self.generic_match = self._expand_ue_variants(self.generic_words)
        self.all_noise_match = self.legal_match | self.branch_match | self.geo_match
        self.non_distinctive_single = {
            t[0] for t in (self.generic_match | self.geo_match) if len(t) == 1
        }
        self.geo_single = {t[0] for t in self.geo_match if len(t) == 1}
        self.generic_single = {t[0] for t in self.generic_match if len(t) == 1}
        self.max_noise_len = max((len(p) for p in self.all_noise_match), default=1)
        self.max_legal_len = max((len(p) for p in self.legal_match), default=1)


def _cell_to_str(val: Any) -> str:
    """Safely convert any Excel/CSV cell value to string without crashing."""
    if val is None:
        return ""
    if isinstance(val, float):
        if pd.isna(val):
            return ""
        if val.is_integer():
            return str(int(val))
        return str(val)
    if pd.isna(val):
        return ""
    return str(val).strip()


def normalize_name(raw_value: Any) -> tuple[bool, tuple[str, ...], tuple[str, ...]]:
    """
    Step 1: Normalize a raw cell value.

    Returns (is_blank, display_tokens, match_tokens).
    - display_tokens: uppercase, accents stripped, special chars -> spaces.
    - match_tokens: display_tokens with UE->U and common industry abbreviations aligned.
    """
    text = _cell_to_str(raw_value)
    if not text:
        return True, (), ()

    text = text.translate(EXTRA_CHAR_MAP)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = NON_ALNUM_RE.sub(" ", text.upper()).strip()
    if not text:
        return True, (), ()

    display_tokens = tuple(text.split())
    match_tokens = tuple(
        TOKEN_MATCH_ALIASES.get(tok.replace("UE", "U"), tok.replace("UE", "U"))
        for tok in display_tokens
    )
    return False, display_tokens, match_tokens


def _collapse_initialisms(tokens: Iterable[str]) -> tuple[str, ...]:
    """Collapse consecutive single-letter tokens (e.g. ('R','L') -> ('RL'), ('T','P','S') -> ('TPS'))."""
    out: list[str] = []
    buf: list[str] = []
    for tok in tokens:
        if len(tok) == 1 and tok.isalpha():
            buf.append(tok)
        else:
            if len(buf) >= 2:
                out.append("".join(buf))
            elif len(buf) == 1:
                out.append(buf[0])
            buf.clear()
            out.append(tok)
    if len(buf) >= 2:
        out.append("".join(buf))
    elif len(buf) == 1:
        out.append(buf[0])
    return tuple(out)


def _canonical_suffix_label(tokens: tuple[str, ...]) -> str:
    """Normalize extracted suffix tokens into clean uppercase output form."""
    collapsed = _collapse_initialisms(tokens)
    joined = " ".join(collapsed)
    if joined in {"PRIVATE LIMITED", "PVT LTD"}:
        return "PVT LTD"
    if joined in {"CO LTD", "CO LIMITED", "LIMITED", "LTD"}:
        return "LTD"
    return joined


@dataclass
class PreparedName:
    raw_key: str
    display_tokens: tuple[str, ...]
    match_tokens: tuple[str, ...]
    core_tokens: tuple[str, ...]
    core_display_tokens: tuple[str, ...]
    leading_geo: tuple[str, ...]
    brand_prefix: tuple[str, ...]
    brand_tokens: tuple[str, ...]
    brand_str: str
    suffix_labels: tuple[str, ...]
    has_pvt_ltd: bool
    has_ltd: bool
    generic_or_geo_first: bool


def _peel_right(
    match_toks: list[str],
    disp_toks: list[str],
    cfg: ExtractorConfig,
    extracted_suffixes: list[tuple[str, ...]],
) -> None:
    """Iteratively peel trailing legal suffixes, branch words, and geography phrases."""
    changed = True
    while changed and len(match_toks) > 1:
        changed = False
        max_k = min(cfg.max_noise_len, len(match_toks) - 1)
        for k in range(max_k, 0, -1):
            tail = tuple(match_toks[-k:])
            if tail in cfg.all_noise_match:
                if tail in cfg.legal_match:
                    extracted_suffixes.append(tuple(disp_toks[-k:]))
                del match_toks[-k:]
                del disp_toks[-k:]
                changed = True
                break


def strip_noise(
    display_tokens: tuple[str, ...],
    match_tokens: tuple[str, ...],
    cfg: ExtractorConfig,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """
    Step 2: Strip legal suffixes, branch/division words, and trailing geography
    for matching purposes only.
    """
    if len(match_tokens) <= 1:
        return match_tokens, display_tokens, ()

    m_toks = list(match_tokens)
    d_toks = list(display_tokens)
    extracted_suffixes: list[tuple[str, ...]] = []

    _peel_right(m_toks, d_toks, cfg, extracted_suffixes)

    if len(m_toks) > 2:
        new_m: list[str] = [m_toks[0]]
        new_d: list[str] = [d_toks[0]]
        i = 1
        while i < len(m_toks):
            matched_len = 0
            max_k = min(cfg.max_legal_len, len(m_toks) - i)
            for k in range(max_k, 0, -1):
                sub = tuple(m_toks[i : i + k])
                if sub in UNAMBIGUOUS_MID_LEGAL:
                    extracted_suffixes.append(tuple(d_toks[i : i + k]))
                    matched_len = k
                    break
            if matched_len:
                i += matched_len
            else:
                new_m.append(m_toks[i])
                new_d.append(d_toks[i])
                i += 1
        if new_m:
            m_toks, d_toks = new_m, new_d
            _peel_right(m_toks, d_toks, cfg, extracted_suffixes)

    while len(m_toks) > 1 and m_toks[-1] in {"OF", "AND", "UND", "Y", "DE", "VE"}:
        m_toks.pop()
        d_toks.pop()

    suffix_labels = tuple(_canonical_suffix_label(s) for s in reversed(extracted_suffixes))
    return tuple(m_toks), tuple(d_toks), suffix_labels


def _extract_paren_geo(raw_value: Any, cfg: ExtractorConfig) -> set[str]:
    """Identify geography tokens inside parentheses/brackets for safe mid-string stripping."""
    text = _cell_to_str(raw_value)
    if not text or ("(" not in text and "[" not in text):
        return set()
    found: set[str] = set()
    for m in PARENS_RE.finditer(text):
        inner = m.group(1) or m.group(2) or ""
        toks = _clean_phrase(inner)
        if toks and all((t.replace("UE", "U") in cfg.geo_single) for t in toks):
            for t in toks:
                found.add(t.replace("UE", "U"))
    return found


def _compute_brand_prefix(core_match: tuple[str, ...], cfg: ExtractorConfig) -> tuple[str, ...]:
    """
    Extract the leading distinctive brand prefix (1 to 3 tokens) used to match against
    the master reference corpus.
    - If first token is distinctive (>=3 chars): take consecutive leading distinctive tokens
      (e.g. GEBRUDER WEISS, FALCON, BROEKMAN, SINOTRANS).
    - If first token is <3 chars (e.g. E CARGO, S GROUP, RL GLOBAL): include next token.
    - If first token is generic/geography (e.g. AIR TIGER, ALL LINK, SHANGHAI SMART):
      extend until the first distinctive token is included (up to 3 tokens).
    """
    collapsed = _collapse_initialisms(core_match)
    if not collapsed:
        return ()

    prefix: list[str] = []
    if collapsed[0] not in cfg.non_distinctive_single:
        for tok in collapsed[:3]:
            if tok not in cfg.non_distinctive_single:
                prefix.append(tok)
            else:
                break
        if len(prefix) == 1 and len(prefix[0]) < 3 and len(collapsed) >= 2:
            prefix.append(collapsed[1])
    else:
        for tok in collapsed[:3]:
            prefix.append(tok)
            if tok not in cfg.non_distinctive_single:
                break
        if all(t in cfg.non_distinctive_single for t in prefix):
            return ()

    return tuple(prefix)


def prepare_name(raw_key: str, cfg: ExtractorConfig) -> PreparedName:
    """Build normalized and noise-stripped representation for one unique raw string."""
    _, display_tokens, match_tokens = normalize_name(raw_key)
    paren_geo = _extract_paren_geo(raw_key, cfg)
    if paren_geo and len(match_tokens) > 2:
        filtered_m = [match_tokens[0]]
        filtered_d = [display_tokens[0]]
        for mt, dt in zip(match_tokens[1:], display_tokens[1:]):
            if mt not in paren_geo:
                filtered_m.append(mt)
                filtered_d.append(dt)
        if filtered_m:
            match_tokens = tuple(filtered_m)
            display_tokens_for_core = tuple(filtered_d)
        else:
            display_tokens_for_core = display_tokens
    else:
        display_tokens_for_core = display_tokens

    core_match, core_display, suffix_labels = strip_noise(display_tokens_for_core, match_tokens, cfg)

    leading_geo: list[str] = []
    idx = 0
    while idx < len(core_match) and core_match[idx] in cfg.geo_single:
        leading_geo.append(core_match[idx])
        idx += 1

    distinctive = [
        tok for tok in core_match if tok not in cfg.non_distinctive_single
    ]
    collapsed_brand = _collapse_initialisms(distinctive)
    brand_str = " ".join(collapsed_brand)
    brand_prefix = _compute_brand_prefix(core_match, cfg)

    has_pvt_ltd = "PVT LTD" in suffix_labels
    has_ltd = has_pvt_ltd or ("LTD" in suffix_labels)
    generic_or_geo_first = bool(match_tokens) and (match_tokens[0] in cfg.non_distinctive_single)

    return PreparedName(
        raw_key=raw_key,
        display_tokens=display_tokens,
        match_tokens=match_tokens,
        core_tokens=core_match,
        core_display_tokens=core_display,
        leading_geo=tuple(leading_geo),
        brand_prefix=brand_prefix,
        brand_tokens=collapsed_brand,
        brand_str=brand_str,
        suffix_labels=suffix_labels,
        has_pvt_ltd=has_pvt_ltd,
        has_ltd=has_ltd,
        generic_or_geo_first=generic_or_geo_first,
    )


def _is_valid_family_prefix(prefix: tuple[str, ...], cfg: ExtractorConfig) -> bool:
    """
    Check Step 4 rules for whether a 1-to-3 word prefix can anchor a family:
    - Must contain at least one distinctive (non-generic, non-geography) word.
    - If 1 word, that word must not be generic or geography.
    """
    if not prefix:
        return False
    if len(prefix) == 1:
        return prefix[0] not in cfg.non_distinctive_single
    return any(tok not in cfg.non_distinctive_single for tok in prefix)


def _build_prefix_families(
    items: list[PreparedName],
    cfg: ExtractorConfig,
) -> tuple[dict[tuple[str, ...], list[PreparedName]], list[PreparedName]]:
    """
    Steps 3 & 4: Build a word-prefix trie (depths 1..3) over core_tokens
    and extract the shortest distinctive prefix for each family.
    """
    families: dict[tuple[str, ...], list[PreparedName]] = {}
    singletons: list[PreparedName] = []

    def partition(prefix: tuple[str, ...], group: list[PreparedName], depth: int) -> None:
        if len(group) < cfg.min_family_size:
            singletons.extend(group)
            return

        if depth >= 1 and _is_valid_family_prefix(prefix, cfg):
            if depth < 3:
                next_tokens = {
                    it.core_tokens[depth] if len(it.core_tokens) > depth else None
                    for it in group
                }
                if len(next_tokens) == 1:
                    only_tok = next(iter(next_tokens))
                    if only_tok is not None:
                        partition(prefix + (only_tok,), group, depth + 1)
                        return
            families[prefix] = group
            return

        if depth >= 3:
            singletons.extend(group)
            return

        by_next: dict[str | None, list[PreparedName]] = defaultdict(list)
        for it in group:
            nxt = it.core_tokens[depth] if len(it.core_tokens) > depth else None
            by_next[nxt].append(it)

        for nxt in sorted(k for k in by_next if k is not None):
            partition(prefix + (nxt,), by_next[nxt], depth + 1)
        if None in by_next:
            singletons.extend(by_next[None])

    partition((), sorted(items, key=lambda x: x.core_tokens), 0)
    return families, singletons


def _fuzzy_brand_similarity(a: PreparedName, b: PreparedName) -> float | None:
    """
    Step 5: Compute RapidFuzz similarity on the BRAND PART ONLY.
    Returns None if guardrails forbid a fuzzy comparison.
    """
    if not a.brand_tokens or not b.brand_tokens:
        return None
    if len(a.brand_str) < 4 or len(b.brand_str) < 4:
        return None
    if a.leading_geo != b.leading_geo:
        return None

    if a.brand_tokens == b.brand_tokens and len(a.brand_tokens) == 1:
        shorter, longer = sorted([a.core_tokens, b.core_tokens], key=len)
        if longer[: len(shorter)] != shorter:
            return None

    return float(max(
        fuzz.token_sort_ratio(a.brand_str, b.brand_str),
        fuzz.ratio(a.brand_str, b.brand_str),
    ))


def _canonical_prefix_text(
    prefix_tokens: tuple[str, ...],
    members: list[PreparedName],
    cfg: ExtractorConfig,
) -> str:
    """
    Step 7: Render clean canonical parent name from family members' display tokens,
    applying suffix_mode ('Never', 'Auto', 'Always').
    """
    k = len(prefix_tokens)
    variants = Counter(
        it.core_display_tokens[:k]
        for it in members
        if len(it.core_display_tokens) >= k
    )
    if variants:
        best_tokens = min(
            variants.keys(),
            key=lambda toks: (-variants[toks], sum(len(t) for t in toks), toks),
        )
        base = " ".join(best_tokens)
    else:
        base = " ".join(prefix_tokens)

    if cfg.suffix_mode == "Never":
        return base

    n = len(members)
    if cfg.suffix_mode == "Auto":
        pvt_count = sum(1 for m in members if m.has_pvt_ltd)
        ltd_count = sum(1 for m in members if m.has_ltd)
        if n > 0 and (pvt_count / n) >= 0.5:
            return f"{base} PVT LTD"
        if n > 0 and (ltd_count / n) >= 0.5:
            return f"{base} LTD"
        return base

    sfx_counts: Counter[str] = Counter()
    for m in members:
        if m.suffix_labels:
            sfx_counts[m.suffix_labels[0]] += 1
    if sfx_counts:
        top_sfx = min(sfx_counts.keys(), key=lambda s: (-sfx_counts[s], s))
        return f"{base} {top_sfx}"
    return base


@dataclass
class MasterEntry:
    reference_name: str
    official_group: str
    prep: PreparedName
    match_prefixes: list[tuple[str, ...]]


def _prepare_master(
    master_items: Iterable[str | tuple[str, str]],
    cfg: ExtractorConfig,
) -> list[MasterEntry]:
    """
    Build the master reference corpus from either:
    - official group strings ('GEBRUDER WEISS')
    - (known_member_name, official_group_name) pairs ('GEBRUEDER WEISS EOOD', 'GEBRUDER WEISS')
    Always includes each official group name itself as a reference entry.
    """
    seen_pairs: set[tuple[str, str]] = set()
    official_groups: set[str] = set()
    pairs: list[tuple[str, str]] = []

    for item in master_items:
        if isinstance(item, tuple) and len(item) == 2:
            ref_s = _cell_to_str(item[0])
            grp_s = _cell_to_str(item[1])
            if not grp_s:
                continue
            official_groups.add(grp_s)
            if ref_s and (ref_s, grp_s) not in seen_pairs:
                seen_pairs.add((ref_s, grp_s))
                pairs.append((ref_s, grp_s))
        else:
            grp_s = _cell_to_str(item)
            if grp_s:
                official_groups.add(grp_s)

    for grp_s in sorted(official_groups):
        if (grp_s, grp_s) not in seen_pairs:
            seen_pairs.add((grp_s, grp_s))
            pairs.append((grp_s, grp_s))

    entries: list[MasterEntry] = []
    for ref_s, grp_s in pairs:
        prep = prepare_name(ref_s, cfg)
        prefixes = [prep.core_tokens]
        if len(prep.core_tokens) >= 3 and prep.core_tokens[-1] == "GROUP":
            prefixes.append(prep.core_tokens[:-1])
        entries.append(MasterEntry(
            reference_name=ref_s,
            official_group=grp_s,
            prep=prep,
            match_prefixes=prefixes,
        ))
    return sorted(entries, key=lambda e: (e.official_group, e.reference_name))


def _match_to_master(
    cand: PreparedName,
    masters: list[MasterEntry],
    cfg: ExtractorConfig,
) -> tuple[str, str, str, str, str] | None:
    """
    Match one unique candidate against the master reference corpus.

    Returns (kind, official_group_or_cleaned, confidence, status, match_reason) or None.
    kind is 'matched' or 'review_80_90'.
    """
    # Tier 1: Exact normalized match (core, collapsed initialisms, or full display tokens)
    cand_collapsed = _collapse_initialisms(cand.core_tokens)
    exact_groups = sorted({
        m.official_group for m in masters
        if (
            cand.core_tokens == m.prep.core_tokens
            or cand_collapsed == _collapse_initialisms(m.prep.core_tokens)
            or cand.display_tokens == m.prep.display_tokens
        )
    })
    if len(exact_groups) == 1:
        grp = exact_groups[0]
        return "matched", grp, "High", STATUS_MATCHED_MASTER, f"master exact match: {grp}"
    if len(exact_groups) > 1:
        names = " vs ".join(exact_groups[:3])
        return "matched", " ".join(cand.display_tokens), "Low", STATUS_NEEDS_REVIEW, f"tie between master groups: {names}"

    # Tier 2: Distinctive full-core prefix match against master groups or known members
    prefix_hits: list[tuple[int, str]] = []
    for m in masters:
        for p in m.match_prefixes:
            if not _is_valid_family_prefix(p, cfg):
                continue
            if len(cand.core_tokens) >= len(p) and cand.core_tokens[: len(p)] == p:
                prefix_hits.append((len(p), m.official_group))
                break
    if prefix_hits:
        max_len = max(length for length, _ in prefix_hits)
        top_groups = sorted({grp for length, grp in prefix_hits if length == max_len})
        if len(top_groups) == 1:
            grp = top_groups[0]
            return "matched", grp, "High", STATUS_MATCHED_MASTER, f"master prefix: {grp}"
        names = " vs ".join(top_groups[:3])
        return "matched", " ".join(cand.display_tokens), "Low", STATUS_NEEDS_REVIEW, f"tie between master groups: {names}"

    # Tier 3: Reference-corpus brand-prefix match against master groups & known members
    if cand.brand_prefix:
        bp_groups: set[str] = set()
        bp_max_len = 0
        for m in masters:
            mbp = m.prep.brand_prefix
            if not mbp:
                continue
            if cand.brand_prefix == mbp or (
                len(cand.brand_prefix) > len(mbp) and cand.brand_prefix[: len(mbp)] == mbp
            ):
                if len(mbp) > bp_max_len:
                    bp_max_len = len(mbp)
                    bp_groups = {m.official_group}
                elif len(mbp) == bp_max_len:
                    bp_groups.add(m.official_group)
        if len(bp_groups) == 1:
            grp = next(iter(bp_groups))
            conf = "High" if bp_max_len >= 2 else "Medium"
            return "matched", grp, conf, STATUS_MATCHED_MASTER, f"master brand prefix: {grp}"
        if len(bp_groups) > 1:
            names = " vs ".join(sorted(bp_groups)[:3])
            return "matched", " ".join(cand.display_tokens), "Low", STATUS_NEEDS_REVIEW, f"tie between master groups: {names}"

    # Tier 4: RapidFuzz brand-part match against master reference corpus
    if not cand.brand_tokens or len(cand.brand_str) < 4:
        return None

    best_per_group: dict[str, float] = {}
    for m in masters:
        sim = _fuzzy_brand_similarity(cand, m.prep)
        if sim is not None and sim >= FUZZY_REVIEW_FLOOR:
            prev = best_per_group.get(m.official_group, -1.0)
            if sim > prev:
                best_per_group[m.official_group] = sim

    if not best_per_group:
        return None

    ranked = sorted(best_per_group.items(), key=lambda x: (-x[1], x[0]))
    best_grp, best_score = ranked[0]

    if best_score >= cfg.fuzzy_threshold:
        if len(ranked) > 1 and (best_score - ranked[1][1]) < 3.0:
            return (
                "matched",
                " ".join(cand.display_tokens),
                "Low",
                STATUS_NEEDS_REVIEW,
                f"tie between master fuzzy {best_score:.0f}%: {best_grp} vs {ranked[1][0]}",
            )
        return "matched", best_grp, "Medium", STATUS_MATCHED_MASTER, f"master fuzzy {best_score:.0f}%: {best_grp}"

    # Fuzzy candidate between 80 and threshold (e.g. 80-90) -> defer to discovery,
    # flag as Needs Review if no discovery family forms
    return (
        "review_80_90",
        best_grp,
        "Low",
        STATUS_NEEDS_REVIEW,
        f"fuzzy {best_score:.0f}% candidate: {best_grp}",
    )


@dataclass
class ExtractionResult:
    parent_name: str
    group_size: int
    confidence: str
    status: str
    match_reason: str
    source: str = ""


def extract_unique_names(
    unique_raw_names: Iterable[str],
    cfg: ExtractorConfig,
    master_names: Iterable[str | tuple[str, str]] | None = None,
) -> dict[str, ExtractionResult]:
    """
    Run Steps 1-8 deterministically on a collection of unique non-blank raw strings.
    Returns mapping raw_string -> ExtractionResult.
    """
    sorted_raw = sorted(set(unique_raw_names))
    prepared = {raw: prepare_name(raw, cfg) for raw in sorted_raw}

    results: dict[str, ExtractionResult] = {}
    unmatched: list[PreparedName] = []
    master_80_90_hints: dict[str, tuple[float, str]] = {}

    # Step 8: Optional Master Reference Corpus first
    masters = _prepare_master(master_names, cfg) if master_names else []
    if masters:
        master_groups: dict[str, list[tuple[PreparedName, str, str, str]]] = defaultdict(list)
        for raw in sorted_raw:
            cand = prepared[raw]
            hit = _match_to_master(cand, masters, cfg)
            if hit is not None:
                kind, target, conf, status, reason = hit
                if kind == "matched":
                    if status == STATUS_NEEDS_REVIEW:
                        results[cand.raw_key] = ExtractionResult(
                            parent_name=target,
                            group_size=1,
                            confidence=conf,
                            status=status,
                            match_reason=reason,
                        )
                    else:
                        master_groups[target].append((cand, conf, status, reason))
                else:
                    # 80-90 fuzzy candidate: let discovery see if uploaded file has siblings
                    sim_val = float(reason.split("%", 1)[0].split()[-1])
                    master_80_90_hints[cand.raw_key] = (sim_val, target)
                    unmatched.append(cand)
            else:
                unmatched.append(cand)

        for official, rows in master_groups.items():
            gsize = len(rows)
            for cand, conf, status, reason in rows:
                results[cand.raw_key] = ExtractionResult(
                    parent_name=official,
                    group_size=gsize,
                    confidence=conf,
                    status=status,
                    match_reason=reason,
                    source=SOURCE_MASTER,
                )
    else:
        unmatched = [prepared[r] for r in sorted_raw]

    if not unmatched:
        return results

    # Steps 3 & 4: Word-prefix tree discovery on remaining unmatched names
    families, singletons = _build_prefix_families(unmatched, cfg)

    family_records: list[dict[str, Any]] = []
    for prefix, members in sorted(families.items(), key=lambda x: x[0]):
        parent_str = _canonical_prefix_text(prefix, members, cfg)
        rep_prep = prepare_name(" ".join(prefix), cfg)
        family_records.append({
            "prefix": prefix,
            "parent": parent_str,
            "rep": rep_prep,
            "members": [(m, "exact", None) for m in members],
        })

    # Step 5a: Fuzzy-merge singletons into existing discovery families
    remaining_singletons: list[PreparedName] = []
    discovery_80_90_hints: dict[str, tuple[float, str]] = {}

    for s in sorted(singletons, key=lambda x: x.raw_key):
        best_idx = -1
        best_sim = -1.0
        second_sim = -1.0
        second_idx = -1
        for idx, fam in enumerate(family_records):
            sim = _fuzzy_brand_similarity(s, fam["rep"])
            if sim is not None and sim >= FUZZY_REVIEW_FLOOR:
                if sim > best_sim:
                    second_sim = best_sim
                    second_idx = best_idx
                    best_sim = sim
                    best_idx = idx
                elif sim > second_sim:
                    second_sim = sim
                    second_idx = idx
        if best_idx >= 0 and best_sim >= cfg.fuzzy_threshold:
            ambiguous = second_sim >= cfg.fuzzy_threshold and (best_sim - second_sim) < 3.0
            if ambiguous:
                discovery_80_90_hints[s.raw_key] = (
                    best_sim,
                    f"tie: {family_records[best_idx]['parent']} vs {family_records[second_idx]['parent']}",
                )
                remaining_singletons.append(s)
            else:
                family_records[best_idx]["members"].append((s, "fuzzy", best_sim))
        else:
            if best_idx >= 0 and best_sim >= FUZZY_REVIEW_FLOOR:
                discovery_80_90_hints[s.raw_key] = (best_sim, family_records[best_idx]["parent"])
            remaining_singletons.append(s)

    # Step 5b: Fuzzy-merge spelling variants among remaining singletons
    blocks: dict[tuple[tuple[str, ...], str], list[int]] = defaultdict(list)
    use_first_char_block = len(remaining_singletons) > 1500
    for i, s in enumerate(remaining_singletons):
        if s.brand_str:
            bkey = s.brand_str[0] if use_first_char_block else "*"
            blocks[(s.leading_geo, bkey)].append(i)

    parent_uf = list(range(len(remaining_singletons)))
    edge_scores: dict[int, float] = {}

    def find(x: int) -> int:
        while parent_uf[x] != x:
            parent_uf[x] = parent_uf[parent_uf[x]]
            x = parent_uf[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            if rx < ry:
                parent_uf[ry] = rx
            else:
                parent_uf[rx] = ry

    for indices in blocks.values():
        m = len(indices)
        if m < 2:
            continue
        for a_pos in range(m):
            i = indices[a_pos]
            for b_pos in range(a_pos + 1, m):
                j = indices[b_pos]
                sim = _fuzzy_brand_similarity(remaining_singletons[i], remaining_singletons[j])
                if sim is None:
                    continue
                if sim >= cfg.fuzzy_threshold:
                    union(i, j)
                    edge_scores[i] = max(edge_scores.get(i, 0.0), sim)
                    edge_scores[j] = max(edge_scores.get(j, 0.0), sim)
                elif sim >= FUZZY_REVIEW_FLOOR:
                    si, sj = remaining_singletons[i], remaining_singletons[j]
                    prev_i = discovery_80_90_hints.get(si.raw_key, (-1.0, ""))[0]
                    if sim > prev_i:
                        discovery_80_90_hints[si.raw_key] = (sim, " ".join(sj.display_tokens))
                    prev_j = discovery_80_90_hints.get(sj.raw_key, (-1.0, ""))[0]
                    if sim > prev_j:
                        discovery_80_90_hints[sj.raw_key] = (sim, " ".join(si.display_tokens))

    singleton_clusters: dict[int, list[int]] = defaultdict(list)
    for i in range(len(remaining_singletons)):
        singleton_clusters[find(i)].append(i)

    true_singletons: list[PreparedName] = []
    for root_idx, idxs in sorted(singleton_clusters.items()):
        if len(idxs) >= cfg.min_family_size:
            members = [remaining_singletons[i] for i in idxs]
            common_len = 0
            min_tok_len = min(len(m.core_tokens) for m in members)
            for pos in range(min(3, min_tok_len)):
                if len({m.core_tokens[pos] for m in members}) == 1:
                    common_len = pos + 1
                else:
                    break
            if common_len >= 1 and _is_valid_family_prefix(members[0].core_tokens[:common_len], cfg):
                prefix = members[0].core_tokens[:common_len]
                parent_str = _canonical_prefix_text(prefix, members, cfg)
            else:
                best_m = min(members, key=lambda m: (-len(m.brand_str), len(" ".join(m.core_display_tokens)), m.raw_key))
                parent_str = " ".join(best_m.core_display_tokens[:3]) if len(best_m.core_display_tokens) > 3 else " ".join(best_m.core_display_tokens)
            gsize = len(members)
            for i in idxs:
                m = remaining_singletons[i]
                sim = edge_scores.get(i, 90.0)
                results[m.raw_key] = ExtractionResult(
                    parent_name=parent_str,
                    group_size=gsize,
                    confidence="Medium",
                    status=STATUS_MATCHED_AUTO_CREATED,
                    match_reason=f"fuzzy {sim:.0f}% variant merge",
                    source=SOURCE_AUTO_CREATED,
                )
        else:
            true_singletons.append(remaining_singletons[idxs[0]])

    # Populate discovery family results
    for fam in family_records:
        prefix = fam["prefix"]
        parent_str = fam["parent"]
        members = fam["members"]
        gsize = len(members)
        generic_first = prefix[0] in cfg.non_distinctive_single
        distinctive_cnt = sum(1 for t in prefix if t not in cfg.non_distinctive_single)

        for m, kind, sim in members:
            if kind == "fuzzy":
                conf, status = "Medium", STATUS_MATCHED_AUTO_CREATED
                reason = f"fuzzy {sim:.0f}%: {parent_str}"
            elif generic_first and gsize < 3 and distinctive_cnt < 2:
                conf, status = "Low", STATUS_NEEDS_REVIEW
                reason = f"generic/geography first word: {parent_str}"
            elif gsize >= 3:
                conf, status = "High", STATUS_MATCHED_AUTO_CREATED
                reason = f"shared prefix: {parent_str}"
            else:
                conf, status = "Medium", STATUS_MATCHED_AUTO_CREATED
                reason = f"shared prefix: {parent_str}"

            results[m.raw_key] = ExtractionResult(
                parent_name=parent_str,
                group_size=gsize,
                confidence=conf,
                status=status,
                match_reason=reason,
                source=SOURCE_AUTO_CREATED,
            )

    # Step 6: Remaining ungrouped names -> Standalone OR Needs Review
    for s in true_singletons:
        cleaned_full = " ".join(s.display_tokens)
        m_hint = master_80_90_hints.get(s.raw_key)
        d_hint = discovery_80_90_hints.get(s.raw_key)

        if d_hint and d_hint[1].startswith("tie: "):
            results[s.raw_key] = ExtractionResult(
                parent_name=cleaned_full,
                group_size=1,
                confidence="Low",
                status=STATUS_NEEDS_REVIEW,
                match_reason=f"tie between parents ({d_hint[0]:.0f}%): {d_hint[1][5:]}",
            )
            continue

        best_hint = None
        if m_hint and d_hint:
            best_hint = m_hint if m_hint[0] >= d_hint[0] else d_hint
        else:
            best_hint = m_hint or d_hint

        if best_hint is not None:
            sim_val, cand_name = best_hint
            results[s.raw_key] = ExtractionResult(
                parent_name=cleaned_full,
                group_size=1,
                confidence="Low",
                status=STATUS_NEEDS_REVIEW,
                match_reason=f"fuzzy {sim_val:.0f}% candidate: {cand_name}",
            )
        elif s.generic_or_geo_first:
            results[s.raw_key] = ExtractionResult(
                parent_name=cleaned_full,
                group_size=1,
                confidence="Low",
                status=STATUS_NEEDS_REVIEW,
                match_reason="generic/geography first word (no siblings)",
            )
        else:
            results[s.raw_key] = ExtractionResult(
                parent_name=cleaned_full,
                group_size=1,
                confidence="Medium",
                status=STATUS_STANDALONE,
                match_reason="distinctive standalone (no siblings)",
            )

    return results


def extract_unique_names_with_registry(
    unique_raw_names: Iterable[str],
    cfg: ExtractorConfig,
    registry_items: Iterable[str | tuple[str, str]],
    registry_sources: dict[str, str],
) -> tuple[dict[str, ExtractionResult], list[dict[str, Any]], list[tuple[str, str, str]]]:
    """Apply the existing discovery rules while collecting registry updates for this run."""
    sorted_raw = sorted(set(unique_raw_names))
    registry_items = list(registry_items)
    baseline = extract_unique_names(sorted_raw, cfg, master_names=registry_items)
    master_entries = _prepare_master(registry_items, cfg)

    group_members: dict[str, set[str]] = defaultdict(set)
    for item in registry_items:
        if isinstance(item, tuple) and len(item) == 2:
            member_name, group_name = _cell_to_str(item[0]), _cell_to_str(item[1])
            if member_name and group_name and member_name != group_name:
                group_members[group_name].add(member_name)

    results: dict[str, ExtractionResult] = {}
    created_groups: dict[str, dict[str, Any]] = {}
    run_updates: list[tuple[str, str, str]] = []

    for raw in sorted_raw:
        cand = prepare_name(raw, cfg)
        base_result = baseline[raw]
        hit = _match_to_master(cand, master_entries, cfg) if master_entries else None
        if hit is not None:
            kind, target, confidence, status, reason = hit
            if status == STATUS_NEEDS_REVIEW or kind == "review_80_90":
                results[raw] = ExtractionResult(
                    parent_name=" ".join(cand.display_tokens),
                    group_size=1,
                    confidence="Low",
                    status=STATUS_NEEDS_REVIEW,
                    match_reason=reason,
                )
                continue

            group_name = target
            group_members[group_name].add(raw)
            source = (
                SOURCE_AUTO_CREATED
                if group_name in created_groups
                else registry_sources.get(group_name.casefold(), SOURCE_MASTER)
            )
            if (
                group_name in created_groups
                and base_result.status == STATUS_MATCHED_AUTO_CREATED
                and base_result.parent_name == group_name
            ):
                result = ExtractionResult(
                    parent_name=group_name,
                    group_size=base_result.group_size,
                    confidence=base_result.confidence,
                    status=base_result.status,
                    match_reason=base_result.match_reason,
                    source=SOURCE_AUTO_CREATED,
                )
            else:
                result_status = (
                    STATUS_MATCHED_AUTO_CREATED
                    if source == SOURCE_AUTO_CREATED
                    else STATUS_MATCHED_MASTER
                )
                result = ExtractionResult(
                    parent_name=group_name,
                    group_size=max(1, len(group_members[group_name])),
                    confidence=confidence,
                    status=result_status,
                    match_reason=reason,
                    source=source,
                )
            results[raw] = result
            run_updates.append((group_name, source, raw))
            master_entries.extend(_prepare_master([(raw, group_name)], cfg))
            if group_name in created_groups and raw not in created_groups[group_name]["members"]:
                created_groups[group_name]["members"].append(raw)
            continue

        results[raw] = base_result
        if base_result.status == STATUS_NEEDS_REVIEW:
            continue

        group_name = base_result.parent_name
        if not group_name:
            continue
        is_new = group_name not in group_members and not any(
            entry.official_group == group_name for entry in master_entries
        )
        group_members[group_name].add(raw)
        run_updates.append((group_name, SOURCE_AUTO_CREATED, raw))
        master_entries.extend(_prepare_master([(raw, group_name)], cfg))
        if is_new:
            created_groups[group_name] = {
                "group_name": group_name,
                "source": SOURCE_AUTO_CREATED,
                "members": [],
            }
            master_entries.extend(_prepare_master([(group_name, group_name)], cfg))
        if group_name in created_groups and raw not in created_groups[group_name]["members"]:
            created_groups[group_name]["members"].append(raw)

    for raw, result in list(results.items()):
        group_name = result.parent_name
        if group_name in group_members and result.status != STATUS_NEEDS_REVIEW:
            group_size = max(result.group_size, len(group_members[group_name]))
            results[raw] = ExtractionResult(
                parent_name=result.parent_name,
                group_size=group_size,
                confidence=result.confidence,
                status=result.status,
                match_reason=result.match_reason,
                source=result.source,
            )

    return results, list(created_groups.values()), run_updates


def process_dataframe_with_registry(
    df: pd.DataFrame,
    agent_column: str,
    cfg: ExtractorConfig,
    registry_items: Iterable[str | tuple[str, str]],
    registry_sources: dict[str, str],
) -> tuple[pd.DataFrame, list[dict[str, Any]], list[tuple[str, str, str]]]:
    """Process rows with persistent registry matching and return updates for saving."""
    if df.empty:
        raise ValueError("The uploaded file contains no data rows.")
    if agent_column not in df.columns:
        raise ValueError(f"Column '{agent_column}' was not found in the selected sheet.")

    out_df = df.copy()
    raw_keys = [_cell_to_str(value) for value in out_df[agent_column].tolist()]
    unique_non_blank = sorted({key for key in raw_keys if key})
    extracted_map, new_groups, run_updates = extract_unique_names_with_registry(
        unique_non_blank, cfg, registry_items, registry_sources
    )

    values: dict[str, list[Any]] = {
        "Parent Name": [],
        "Group Size": [],
        "Confidence": [],
        "Status": [],
        "Source": [],
        "Match Reason": [],
    }
    for key in raw_keys:
        if not key:
            values["Parent Name"].append("")
            values["Group Size"].append(0)
            values["Confidence"].append("Low")
            values["Status"].append(STATUS_NEEDS_REVIEW)
            values["Source"].append("")
            values["Match Reason"].append("blank cell")
            continue
        result = extracted_map[key]
        for column, value in (
            ("Parent Name", result.parent_name),
            ("Group Size", result.group_size),
            ("Confidence", result.confidence),
            ("Status", result.status),
            ("Source", result.source),
            ("Match Reason", result.match_reason),
        ):
            values[column].append(value)

    for column, column_values in values.items():
        out_df[column] = column_values
    return out_df, new_groups, run_updates


def process_dataframe(
    df: pd.DataFrame,
    agent_column: str,
    cfg: ExtractorConfig,
    master_names: Iterable[str | tuple[str, str]] | None = None,
) -> pd.DataFrame:
    """
    Process a DataFrame of any size by deduplicating agent_column first,
    running extraction on unique names, and mapping results back to all rows.
    Never modifies or drops original columns/rows.
    """
    if df.empty:
        raise ValueError("The uploaded file contains no data rows.")
    if agent_column not in df.columns:
        raise ValueError(f"Column '{agent_column}' was not found in the selected sheet.")

    out_df = df.copy()

    raw_keys = [_cell_to_str(v) for v in out_df[agent_column].tolist()]
    unique_non_blank = sorted({k for k in raw_keys if k})

    extracted_map = extract_unique_names(unique_non_blank, cfg, master_names=master_names)

    parent_col: list[str] = []
    size_col: list[int] = []
    conf_col: list[str] = []
    status_col: list[str] = []
    reason_col: list[str] = []
    source_col: list[str] = []

    for k in raw_keys:
        if not k:
            parent_col.append("")
            size_col.append(0)
            conf_col.append("Low")
            status_col.append(STATUS_NEEDS_REVIEW)
            reason_col.append("blank cell")
            source_col.append("")
        else:
            res = extracted_map[k]
            parent_col.append(res.parent_name)
            size_col.append(res.group_size)
            conf_col.append(res.confidence)
            status_col.append(res.status)
            reason_col.append(res.match_reason)
            source_col.append(res.source)

    col_names = ["Parent Name", "Group Size", "Confidence", "Status", "Source", "Match Reason"]
    for cname, values in zip(col_names, [parent_col, size_col, conf_col, status_col, source_col, reason_col]):
        out_df[cname] = values

    return out_df


def detect_agent_column(df: pd.DataFrame) -> str | None:
    """Heuristically pick the most likely company/agent name column."""
    if df.empty or len(df.columns) == 0:
        return None

    keywords = [
        ("agent", 50),
        ("company", 45),
        ("customer", 40),
        ("forwarder", 40),
        ("consignee", 35),
        ("shipper", 35),
        ("vendor", 30),
        ("supplier", 30),
        ("client", 30),
        ("party", 25),
        ("entity", 25),
        ("name", 20),
    ]

    best_col = str(df.columns[0])
    best_score = -1e9

    sample = df.head(200)
    for col in df.columns:
        col_str = str(col)
        col_lower = col_str.lower()
        if col_lower in {"parent name", "group name", "group size", "confidence", "needs review", "status", "source", "match reason"}:
            score = -100.0
        else:
            score = 0.0
            for kw, pts in keywords:
                if kw in col_lower:
                    score += pts

        vals = [_cell_to_str(v) for v in sample[col].tolist()]
        non_empty = [v for v in vals if v]
        if not non_empty:
            score -= 200.0
        else:
            avg_len = sum(len(v) for v in non_empty) / len(non_empty)
            alpha_ratio = sum(1 for v in non_empty if any(ch.isalpha() for ch in v)) / len(non_empty)
            score += min(avg_len, 40.0) * 0.5 + alpha_ratio * 25.0

        if score > best_score:
            best_score = score
            best_col = col
    return best_col
