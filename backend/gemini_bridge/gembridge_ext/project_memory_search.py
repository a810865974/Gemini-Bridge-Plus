"""Read-only candidate recall and field-aware ranking for project memory."""
import json
import re
import unicodedata
from typing import NamedTuple


MAX_TERMS = 8
_SEPARATORS = re.compile(r"[\s,、;。?!()【】《》〈〉|/:]+")
_HAN = r"\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002ebef\U00030000-\U000323af"
_BOUNDARY = re.compile(rf"(?<=[{_HAN}])(?=[a-z0-9]{{2}})|(?<=[a-z0-9]{{2}})(?=[{_HAN}])")
_WEIGHTS = {"title": 8, "conclusion": 5, "decisions": 4, "discussion.summary": 4,
            "summary": 4, "tags": 3, "modules": 3}


class QueryPlan(NamedTuple):
    terms: list[str]
    literal_only: bool = False


def _normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


def split_query(raw_query):
    query = _normalize(raw_query).strip()
    if not query:
        return QueryPlan([])
    tokens = list(filter(None, _SEPARATORS.split(query)))
    if (not tokens or '"' in query or "*" in query
            or any(not any(ch.isalnum() for ch in token) for token in tokens)):
        return QueryPlan([query], True)
    terms = {}
    for token in tokens:
        token = token.strip(".'\x60“”‘’…-~[]{}")
        for term in _BOUNDARY.split(token):
            if not term:
                continue
            terms[term] = None
            if len(terms) == MAX_TERMS:
                return QueryPlan(list(terms))
    return QueryPlan(list(terms))


def _literal(value):
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def build_recall(terms, *, has_trigram, literal_only=False):
    phrases, patterns = [], []
    for term in terms:
        if has_trigram and not literal_only and len(term) >= 3 and term.isalnum():
            phrases.append(f'"{term}"')
        else:
            patterns.append("%" + _literal(term) + "%")
    clauses, args = [], []
    if phrases:
        clauses.append("c.rowid IN (SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?)")
        args.append(" OR ".join(phrases))
    if patterns:
        likes = " OR ".join(["body LIKE ? ESCAPE '\\'"] * len(patterns))
        clauses.append("c.rowid IN (SELECT rowid FROM memory_fts WHERE " + likes + ")")
        args.extend(patterns)
    return "(" + " OR ".join(clauses) + ")", args


def parse_digest(digest_json):
    if not digest_json:
        return None
    try:
        digest = json.loads(digest_json)
    except (ValueError, TypeError, RecursionError):
        return None
    return digest if isinstance(digest, dict) else None


def extract_fields(excerpt, digest_json, *, include_excerpt=True):
    fields = [(2, _normalize(excerpt))] if include_excerpt else []
    pending = list((parse_digest(digest_json) or {}).items())
    while pending:
        key, value = pending.pop()
        if isinstance(value, str):
            fields.append((_WEIGHTS.get(key, 2), _normalize(value)))
        elif isinstance(value, list):
            pending.extend((key, child) for child in value)
        elif isinstance(value, dict):
            for name, child in value.items():
                field = "discussion.summary" if key == "discussion" and name == "summary" else key
                pending.append((field, child))
    return sorted(fields, reverse=True, key=lambda field: field[0])


def score_candidate(terms, fields):
    hits = score = 0
    last_hit = ""
    for term in terms:
        pattern = None
        if term.isascii() and term.isalpha() and len(term) <= 2:
            pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(term) + r"(?![A-Za-z0-9_])", re.I)
        for weight, value in fields:
            matched = pattern.search(value) if pattern else term in value
            if matched:
                hits += 1
                score += weight
                last_hit = term
                break
    if hits == 1 and len(terms) > 1 and len(last_hit) == 1:
        return 0, 0
    return hits, score


def rank_candidates(rows, terms, *, allow_relaxation=True, include_excerpt=True):
    minimum = (len(terms) + 1) // 2
    matches, partial = [], []
    for row in rows:
        excerpt = row["excerpt"] if include_excerpt else None
        fields = extract_fields(excerpt, row.pop("digest_json"), include_excerpt=include_excerpt)
        hits, score = score_candidate(terms, fields)
        key = (-hits, -score, -row["occurred_at"], row["cycle_id"])
        if hits >= minimum:
            matches.append((key, row))
        elif allow_relaxation and len(terms) == 3 and hits == 1:
            partial.append((key, row))
    ranked = sorted(matches) if matches else sorted(partial)[:5]
    return [row for _, row in ranked]


def fallback_bigrams(terms, literal_only=False):
    if literal_only or len(terms) != 1 or not re.fullmatch(rf"[{_HAN}]{{4,16}}", terms[0]):
        return []
    word = terms[0]
    grams = list(dict.fromkeys(word[i:i + 2] for i in range(len(word) - 1)))
    return grams if len(grams) >= 2 else []
