"""Plant-biology Boolean Query AST parser, synonym expander, 4-DB compiler, and local evaluator."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence, Tuple


DEFAULT_MEDICINAL_PLANT_SPECIES: List[str] = [
    "Salvia miltiorrhiza",
    "Panax ginseng",
    "Panax notoginseng",
    "Artemisia annua",
    "Glycyrrhiza uralensis",
    "Astragalus membranaceus",
    "Coptis chinensis",
    "Lonicera japonica",
    "Ginkgo biloba",
    "Taxus brevifolia",
    "Taxus chinensis",
    "Catharanthus roseus",
    "Papaver somniferum",
    "Cinchona pubescens",
    "Salix alba",
    "Digitalis purpurea",
    "Camptotheca acuminata",
    "Echinacea purpurea",
    "Hypericum perforatum",
    "Matricaria chamomilla",
    "Lavandula angustifolia",
    "Mentha piperita",
    "Curcuma longa",
    "Withania somnifera",
    "Aloe vera",
    "Zingiber officinale",
    "Allium sativum",
    "Lycium barbarum",
    "Cinnamomum cassia",
    "Dioscorea polystachya",
]

MEDICINAL_PLANT_KEYS = {"medicinal plant", "medicinal plants", "药用植物"}

# --- Plant biology domain synonym & Chinese-to-English scientific dictionary ---
PLANT_SYNONYMS: Dict[str, List[str]] = {
    "atp-binding cassette": ["ATP-binding cassette", "ABC transporter", "ABC transporters", "ABCG", "ABCC", "ABCB"],
    "atp-binding cassette transporter": ["ATP-binding cassette transporter", "ATP-binding cassette", "ABC transporter", "ABC transporters", "ABCG", "ABCC", "ABCB"],
    "atp-binding cassette transporters": ["ATP-binding cassette transporters", "ATP-binding cassette", "ABC transporter", "ABC transporters", "ABCG", "ABCC", "ABCB"],
    "abc transporter": ["ABC transporter", "ABC transporters", "ATP-binding cassette", "ABCG", "ABCC", "ABCB"],
    "abc transporters": ["ABC transporter", "ABC transporters", "ATP-binding cassette", "ABCG", "ABCC", "ABCB"],
    "abc": ["ABC transporter", "ABC transporters", "ATP-binding cassette", "ABCG", "ABCC", "ABCB"],
    "abc转运蛋白": ["ABC transporter", "ABC transporters", "ATP-binding cassette", "ABCG", "ABCC", "ABCB"],
    "medicinal plant": ["medicinal plant", "medicinal plants", "medicinal herb", "medicinal properties", "specialized metabolite", "secondary metabolite"],
    "medicinal plants": ["medicinal plant", "medicinal plants", "medicinal herb", "medicinal properties", "specialized metabolite", "secondary metabolite"],
    "药用植物": ["medicinal plant", "medicinal plants", "medicinal herb", "medicinal properties", "specialized metabolite", "secondary metabolite"],
    "丹参": ["Salvia miltiorrhiza", "S. miltiorrhiza", "danshen"],
    "salvia miltiorrhiza": ["Salvia miltiorrhiza", "S. miltiorrhiza", "danshen"],
    "拟南芥": ["Arabidopsis thaliana", "Arabidopsis"],
    "arabidopsis": ["Arabidopsis thaliana", "Arabidopsis"],
    "水稻": ["Oryza sativa", "rice"],
    "长春花": ["Catharanthus roseus", "C. roseus"],
    "人参": ["Panax ginseng", "P. ginseng"],
    "青蒿": ["Artemisia annua", "A. annua"],
    "红豆杉": ["Taxus", "paclitaxel"],
    "甘草": ["Glycyrrhiza", "licorice"],
    "次生代谢": ["secondary metabolite", "secondary metabolism", "specialized metabolism"],
    "次生代谢物": ["secondary metabolite", "secondary metabolites", "specialized metabolite"],
    "脱落酸": ["abscisic acid", "ABA"],
    "aba": ["abscisic acid", "ABA"],
    "茉莉酸": ["jasmonic acid", "jasmonate"],
    "水杨酸": ["salicylic acid"],
    "活性氧": ["reactive oxygen species", "ROS"],
}

PUBMED_MESH_MAP: Dict[str, str] = {
    "atp-binding cassette": '"ATP-Binding Cassette Transporters"[mh]',
    "atp-binding cassette transporter": '"ATP-Binding Cassette Transporters"[mh]',
    "atp-binding cassette transporters": '"ATP-Binding Cassette Transporters"[mh]',
    "abc transporter": '"ATP-Binding Cassette Transporters"[mh]',
    "abc transporters": '"ATP-Binding Cassette Transporters"[mh]',
    "medicinal plant": '"Plants, Medicinal"[mh]',
    "medicinal plants": '"Plants, Medicinal"[mh]',
    "salvia miltiorrhiza": '"Salvia miltiorrhiza"[mh]',
    "arabidopsis thaliana": '"Arabidopsis"[mh]',
    "arabidopsis": '"Arabidopsis"[mh]',
    "abscisic acid": '"Abscisic Acid"[mh]',
}


# --- AST Node Types ---
class QueryNode:
    def to_dict(self) -> Dict[str, Any]:
        raise NotImplementedError


@dataclass
class TermNode(QueryNode):
    value: str
    is_phrase: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {"type": "TERM", "value": self.value, "is_phrase": self.is_phrase}


@dataclass
class NotNode(QueryNode):
    child: QueryNode

    def to_dict(self) -> Dict[str, Any]:
        return {"type": "NOT", "child": self.child.to_dict()}


@dataclass
class BinaryNode(QueryNode):
    op: str  # "AND" | "OR"
    left: QueryNode
    right: QueryNode

    def to_dict(self) -> Dict[str, Any]:
        return {"type": self.op, "left": self.left.to_dict(), "right": self.right.to_dict()}


def node_from_dict(data: Dict[str, Any]) -> QueryNode:
    t = data["type"]
    if t == "TERM":
        return TermNode(value=data["value"], is_phrase=bool(data.get("is_phrase", False)))
    if t == "NOT":
        return NotNode(child=node_from_dict(data["child"]))
    return BinaryNode(op=t, left=node_from_dict(data["left"]), right=node_from_dict(data["right"]))


# --- Preprocessing & Tokenization ---
# Detect patterns like "ATP-Binding Cassette (ABC) Transporters" where (ABC) is an inline acronym,
# NOT a boolean group containing AND/OR/NOT.
INLINE_ACRONYM_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9\- ]{3,45}?)\s*\(([A-Za-z][A-Za-z0-9\-]{1,12})\)\s*([A-Za-z][A-Za-z0-9\-]{2,20})?"
)

TOKEN_RE = re.compile(
    r'\s*(?:(\()|(\))|"([^"]+)"|\'([^\']+)\'|(&&|&|\|\||\||AND\b|OR\b|NOT\b)|([^\s()&|"\']+))',
    re.IGNORECASE,
)


def _preprocess_natural_query(raw_query: str) -> str:
    """Convert natural connectors (&, |, full-width punctuation) and inline acronyms into clean Boolean syntax."""
    q = raw_query.strip()
    q = q.replace("（", "(").replace("）", ")").replace("“", '"').replace("”", '"')
    q = q.replace("；", ";").replace("，", ",")

    # Check if user already wrote explicit Boolean operators
    has_explicit_bool = bool(re.search(r"\b(AND|OR|NOT)\b", q, re.IGNORECASE))

    # Replace inline acronym patterns like `ATP-Binding Cassette (ABC) Transporters`
    # with `("ATP-Binding Cassette Transporters" OR "ABC Transporters" OR "ATP-Binding Cassette")`
    def _expand_acronym(match: re.Match[str]) -> str:
        full_prefix = match.group(1).strip()
        acronym = match.group(2).strip()
        suffix = (match.group(3) or "").strip()
        # Do NOT rewrite if inside parentheses is a Boolean expression or looks like a clause
        if re.search(r"\b(AND|OR|NOT)\b", acronym, re.IGNORECASE):
            return match.group(0)
        # Heuristic: acronym should mostly be uppercase or short alpha-num (e.g., ABC, ABA, ROS, PDR)
        if not (acronym.isupper() or len(acronym) <= 5):
            return match.group(0)
        variants = []
        if suffix:
            variants.append(f'"{full_prefix} {suffix}"')
            variants.append(f'"{acronym} {suffix}"')
            variants.append(f'"{full_prefix}"')
        else:
            variants.append(f'"{full_prefix}"')
            variants.append(f'"{acronym}"')
        return "(" + " OR ".join(dict.fromkeys(variants)) + ")"

    q = INLINE_ACRONYM_RE.sub(_expand_acronym, q)

    # If user joined distinct concepts with `&`, `;`, or `+` without explicit AND/OR,
    # quote multi-word concept phrases on each side of `&` so they don't break into individual words.
    if not has_explicit_bool and ("&" in q or ";" in q):
        parts = re.split(r"\s*(?:&|;)\s*", q)
        cleaned_parts: List[str] = []
        for part in parts:
            part = part.strip()
            if not part:
                continue
            if part.startswith("(") and part.endswith(")"):
                cleaned_parts.append(part)
            elif " " in part and not (part.startswith('"') and part.endswith('"')):
                cleaned_parts.append(f'"{part}"')
            else:
                cleaned_parts.append(part)
        if cleaned_parts:
            q = " AND ".join(cleaned_parts)

    # If user wrote an unparenthesized query combining OR and AND (e.g.,
    # `ABC or ATP-Binding Cassette Transporters and Medicinal Plants`),
    # group each AND-separated clause containing OR in parentheses so `(A OR B) AND C`
    # matches natural literature-search intent rather than exploding bare `A`.
    if "(" not in q and ")" not in q and re.search(r"\bAND\b", q, re.IGNORECASE) and re.search(r"\bOR\b", q, re.IGNORECASE):
        and_clauses = re.split(r"\s+\bAND\b\s+", q, flags=re.IGNORECASE)
        grouped = [
            f"({c.strip()})" if re.search(r"\bOR\b", c, re.IGNORECASE) else c.strip()
            for c in and_clauses
            if c.strip()
        ]
        q = " AND ".join(grouped)

    return q


def tokenize_boolean(expr: str) -> List[Tuple[str, str]]:
    raw_tokens: List[Tuple[str, str]] = []
    pos = 0
    while pos < len(expr):
        m = TOKEN_RE.match(expr, pos)
        if not m:
            pos += 1
            continue
        pos = m.end()
        lp, rp, dq, sq, op, word = m.groups()
        if lp:
            raw_tokens.append(("LPAREN", "("))
        elif rp:
            raw_tokens.append(("RPAREN", ")"))
        elif dq is not None:
            raw_tokens.append(("PHRASE", dq.strip()))
        elif sq is not None:
            raw_tokens.append(("PHRASE", sq.strip()))
        elif op:
            up = op.upper()
            if up in ("&", "&&", "AND"):
                raw_tokens.append(("AND", "AND"))
            elif up in ("|", "||", "OR"):
                raw_tokens.append(("OR", "OR"))
            elif up == "NOT":
                raw_tokens.append(("NOT", "NOT"))
        elif word:
            w = word.strip(",")
            if w:
                raw_tokens.append(("WORD", w))

    # Coalesce consecutive unquoted WORD tokens into multi-word concept phrases
    # (e.g., `ATP-Binding Cassette Transporters` -> single PHRASE token).
    tokens: List[Tuple[str, str]] = []
    word_buf: List[str] = []

    def _flush_words() -> None:
        if not word_buf:
            return
        if len(word_buf) == 1:
            tokens.append(("WORD", word_buf[0]))
        else:
            tokens.append(("PHRASE", " ".join(word_buf)))
        word_buf.clear()

    for kind, val in raw_tokens:
        if kind == "WORD":
            word_buf.append(val)
        else:
            _flush_words()
            tokens.append((kind, val))
    _flush_words()
    return tokens


class _BooleanParser:
    """Recursive-descent parser: OR < AND (implicit AND supported) < NOT < primary."""

    def __init__(self, tokens: List[Tuple[str, str]]) -> None:
        self.tokens = tokens
        self.idx = 0

    def peek(self) -> Tuple[str, str] | None:
        return self.tokens[self.idx] if self.idx < len(self.tokens) else None

    def consume(self) -> Tuple[str, str]:
        tok = self.tokens[self.idx]
        self.idx += 1
        return tok

    def parse(self) -> QueryNode:
        if not self.tokens:
            raise ValueError("Empty query expression")
        node = self.parse_or()
        return node

    def parse_or(self) -> QueryNode:
        node = self.parse_and()
        while self.peek() and self.peek()[0] == "OR":
            self.consume()
            right = self.parse_and()
            node = BinaryNode("OR", node, right)
        return node

    def parse_and(self) -> QueryNode:
        node = self.parse_not()
        while self.peek() and self.peek()[0] in ("AND", "NOT", "LPAREN", "PHRASE", "WORD"):
            if self.peek()[0] == "AND":
                self.consume()
            right = self.parse_not()
            node = BinaryNode("AND", node, right)
        return node

    def parse_not(self) -> QueryNode:
        if self.peek() and self.peek()[0] == "NOT":
            self.consume()
            return NotNode(self.parse_not())
        return self.parse_primary()

    def parse_primary(self) -> QueryNode:
        tok = self.peek()
        if not tok:
            raise ValueError("Unexpected end of Boolean expression")
        kind, val = tok
        if kind == "LPAREN":
            self.consume()
            node = self.parse_or()
            if self.peek() and self.peek()[0] == "RPAREN":
                self.consume()
            return node
        if kind == "PHRASE":
            self.consume()
            return TermNode(value=val, is_phrase=True)
        if kind == "WORD":
            self.consume()
            return TermNode(value=val, is_phrase=(" " in val))
        # Stray operator fallback
        self.consume()
        return TermNode(value=val, is_phrase=False)


def parse_boolean_query(raw_query: str) -> QueryNode:
    preprocessed = _preprocess_natural_query(raw_query)
    tokens = tokenize_boolean(preprocessed)
    if not tokens:
        raise ValueError(f"Could not parse query: {raw_query!r}")
    return _BooleanParser(tokens).parse()


def _or_chain(terms: Sequence[str]) -> QueryNode:
    nodes = [TermNode(value=t, is_phrase=(" " in t or "-" in t)) for t in terms]
    cur: QueryNode = nodes[0]
    for nxt in nodes[1:]:
        cur = BinaryNode("OR", cur, nxt)
    return cur


def expand_plant_synonyms(
    node: QueryNode,
    medicinal_species: Sequence[str] | None = None,
) -> QueryNode:
    """Expand known plant/Chinese/molecular leaf terms into OR synonym clusters."""
    species_list = list(medicinal_species) if medicinal_species is not None else list(DEFAULT_MEDICINAL_PLANT_SPECIES)
    if isinstance(node, TermNode):
        key = node.value.lower().strip()
        # Direct match
        if key in PLANT_SYNONYMS:
            # Avoid retaining overly ambiguous bare acronym (like bare "ABC") when disambiguated phrases exist
            base_list = list(PLANT_SYNONYMS[key]) if key == "abc" else [node.value] + list(PLANT_SYNONYMS[key])
            if key in MEDICINAL_PLANT_KEYS and species_list:
                base_list.extend(species_list)
            variants = list(dict.fromkeys(base_list))
            # Remove pure Chinese token if English scientific variants exist
            eng_variants = [v for v in variants if not re.search(r"[\u4e00-\u9fff]", v)]
            chosen = eng_variants if eng_variants else variants
            return _or_chain(chosen)
        # Singular/plural harmonization for multi-word English phrases (e.g., "medicinal plants" <-> "medicinal plant")
        if " " in node.value and node.value.lower().endswith("s") and not node.value.lower().endswith("ss"):
            singular = node.value[:-1]
            if singular.lower() in PLANT_SYNONYMS:
                base_list = [node.value, singular] + list(PLANT_SYNONYMS[singular.lower()])
                if singular.lower() in MEDICINAL_PLANT_KEYS and species_list:
                    base_list.extend(species_list)
                variants = list(dict.fromkeys(base_list))
                return _or_chain(variants)
            return _or_chain([node.value, singular])
        return node
    if isinstance(node, NotNode):
        return NotNode(child=node.child)  # Do not over-expand exclusions
    if isinstance(node, BinaryNode):
        return BinaryNode(
            op=node.op,
            left=expand_plant_synonyms(node.left, medicinal_species=species_list),
            right=expand_plant_synonyms(node.right, medicinal_species=species_list),
        )
    return node


def extract_positive_terms(node: QueryNode) -> List[str]:
    """Return all non-negated leaf terms for relevance scoring."""
    if isinstance(node, TermNode):
        return [node.value]
    if isinstance(node, NotNode):
        return []
    if isinstance(node, BinaryNode):
        return extract_positive_terms(node.left) + extract_positive_terms(node.right)
    return []


def extract_negative_terms(node: QueryNode) -> List[str]:
    if isinstance(node, NotNode):
        return extract_positive_terms(node.child)
    if isinstance(node, BinaryNode):
        return extract_negative_terms(node.left) + extract_negative_terms(node.right)
    return []


# --- Compilers for the 4 Databases ---
def _quote_if_needed(val: str, always_quote_multi: bool = True) -> str:
    if always_quote_multi and (" " in val or "-" in val):
        return f'"{val}"'
    return val


def _flatten_same_op(node: QueryNode, op: str) -> List[QueryNode]:
    if isinstance(node, BinaryNode) and node.op == op:
        return _flatten_same_op(node.left, op) + _flatten_same_op(node.right, op)
    return [node]


def compile_wos(node: QueryNode, year_from: int, year_to: int) -> str:
    def _rec(n: QueryNode) -> str:
        if isinstance(n, TermNode):
            return _quote_if_needed(n.value)
        if isinstance(n, NotNode):
            return f"NOT ({_rec(n.child)})"
        if isinstance(n, BinaryNode):
            parts = [_rec(ch) for ch in _flatten_same_op(n, n.op)]
            return "(" + f" {n.op} ".join(parts) + ")"
        return ""

    inner = _rec(node)
    return f"TS={inner} AND PY=({year_from}-{year_to})"


def compile_pubmed(node: QueryNode, year_from: int, year_to: int) -> str:
    def _rec(n: QueryNode) -> str:
        if isinstance(n, TermNode):
            q = _quote_if_needed(n.value)
            mesh = PUBMED_MESH_MAP.get(n.value.lower().strip())
            if mesh:
                return f"({q}[tiab] OR {mesh})"
            return f"{q}[tiab]"
        if isinstance(n, NotNode):
            return f"NOT ({_rec(n.child)})"
        if isinstance(n, BinaryNode):
            children = _flatten_same_op(n, n.op)
            if n.op == "OR":
                parts: List[str] = []
                meshes: List[str] = []
                for ch in children:
                    if isinstance(ch, TermNode):
                        parts.append(f"{_quote_if_needed(ch.value)}[tiab]")
                        m = PUBMED_MESH_MAP.get(ch.value.lower().strip())
                        if m and m not in meshes:
                            meshes.append(m)
                    else:
                        parts.append(_rec(ch))
                return "(" + " OR ".join(parts + meshes) + ")"
            parts = [_rec(ch) for ch in children]
            return "(" + f" {n.op} ".join(parts) + ")"
        return ""

    inner = _rec(node)
    return f'{inner} AND ("{year_from}/01/01"[PDAT] : "{year_to}/12/31"[PDAT])'


def compile_openalex(node: QueryNode) -> str:
    """Compile AST to OpenAlex boolean query syntax (uppercase AND/OR/NOT, quoted phrases)."""
    def _rec(n: QueryNode) -> str:
        if isinstance(n, TermNode):
            return _quote_if_needed(n.value)
        if isinstance(n, NotNode):
            return f"NOT ({_rec(n.child)})"
        if isinstance(n, BinaryNode):
            parts = [_rec(ch) for ch in _flatten_same_op(n, n.op)]
            return "(" + f" {n.op} ".join(parts) + ")"
        return ""

    return _rec(node)


def compile_openalex_chunks(node: QueryNode, max_or_terms: int = 10) -> List[str]:
    """Split oversized OR clauses (e.g., 30 medicinal plant species) into compact OpenAlex subqueries."""
    if isinstance(node, BinaryNode) and node.op == "AND":
        and_parts = _flatten_same_op(node, "AND")
        # Find the largest OR branch to chunk if it exceeds max_or_terms
        best_idx = -1
        best_len = max_or_terms
        for i, part in enumerate(and_parts):
            if isinstance(part, BinaryNode) and part.op == "OR":
                or_items = _flatten_same_op(part, "OR")
                if len(or_items) > best_len:
                    best_len = len(or_items)
                    best_idx = i
        if best_idx >= 0:
            or_items = _flatten_same_op(and_parts[best_idx], "OR")
            other_strs = [compile_openalex(p) for j, p in enumerate(and_parts) if j != best_idx]
            queries: List[str] = []
            for start in range(0, len(or_items), max_or_terms):
                chunk = or_items[start : start + max_or_terms]
                chunk_str = "(" + " OR ".join(compile_openalex(c) for c in chunk) + ")"
                combined = "(" + " AND ".join(other_strs + [chunk_str]) + ")"
                queries.append(combined)
            return queries
    if isinstance(node, BinaryNode) and node.op == "OR":
        or_items = _flatten_same_op(node, "OR")
        if len(or_items) > max_or_terms:
            return [
                "(" + " OR ".join(compile_openalex(c) for c in or_items[i : i + max_or_terms]) + ")"
                for i in range(0, len(or_items), max_or_terms)
            ]
    return [compile_openalex(node)]


def compile_europepmc_biorxiv(node: QueryNode, year_from: int, year_to: int) -> str:
    """Compile AST to Europe PMC bioRxiv preprint boolean query."""
    def _rec(n: QueryNode) -> str:
        if isinstance(n, TermNode):
            return _quote_if_needed(n.value)
        if isinstance(n, NotNode):
            return f"NOT ({_rec(n.child)})"
        if isinstance(n, BinaryNode):
            parts = [_rec(ch) for ch in _flatten_same_op(n, n.op)]
            return "(" + f" {n.op} ".join(parts) + ")"
        return ""

    inner = _rec(node)
    return f'SRC:PPR AND (PUBLISHER:"bioRxiv" OR DOI:10.1101*) AND {inner} AND (FIRST_PDATE:[{year_from}-01-01 TO {year_to}-12-31])'


PLANT_GENE_FAMILY_RE = re.compile(r"^[A-Za-z]{3,6}$")


def term_matches_text(term: str, haystack_lower: str) -> bool:
    """Match a term against lowercase text, including plant gene-nomenclature forms (e.g., SmABCG24, LeABCG1, OsABCB14)."""
    needle = (term or "").lower().strip()
    if not needle:
        return True
    if " " in needle or "-" in needle:
        pattern = re.escape(needle).replace(r"\-", r"[\s\-]+").replace(r"\ ", r"\s+")
        return bool(re.search(rf"\b{pattern}\b", haystack_lower))
    if re.search(rf"\b{re.escape(needle)}s?\b", haystack_lower):
        return True
    # Plant gene family nomenclature: [1-4 letter species prefix] + [FAMILY] + [digits] (e.g., SmABCG24, AtABCG25, PgABC14)
    if PLANT_GENE_FAMILY_RE.fullmatch(term.strip()):
        if re.search(rf"\b[a-z]{{1,4}}{re.escape(needle)}\d+[a-z0-9\-]*\b", haystack_lower):
            return True
    return False


def evaluate_ast_on_text(node: QueryNode, text: str) -> bool:
    """Evaluate exact Boolean AST locally against a title+abstract string (for bioRxiv API batches & scoring)."""
    haystack = (text or "").lower()
    if isinstance(node, TermNode):
        return term_matches_text(node.value, haystack)
    if isinstance(node, NotNode):
        return not evaluate_ast_on_text(node.child, haystack)
    if isinstance(node, BinaryNode):
        if node.op == "AND":
            return evaluate_ast_on_text(node.left, haystack) and evaluate_ast_on_text(node.right, haystack)
        return evaluate_ast_on_text(node.left, haystack) or evaluate_ast_on_text(node.right, haystack)
    return False


def simplify_ast(node: QueryNode) -> QueryNode:
    """Flatten nested same-op AND/OR chains and deduplicate identical leaf terms."""
    if isinstance(node, TermNode):
        return node
    if isinstance(node, NotNode):
        return NotNode(child=simplify_ast(node.child))
    if isinstance(node, BinaryNode):
        items: List[QueryNode] = []

        def _collect(n: QueryNode) -> None:
            if isinstance(n, BinaryNode) and n.op == node.op:
                _collect(n.left)
                _collect(n.right)
            else:
                items.append(simplify_ast(n))

        _collect(node)
        deduped: List[QueryNode] = []
        seen_terms: set[str] = set()
        for it in items:
            if isinstance(it, TermNode):
                k = it.value.lower().strip()
                if k in seen_terms:
                    continue
                seen_terms.add(k)
            deduped.append(it)
        cur = deduped[0]
        for nxt in deduped[1:]:
            cur = BinaryNode(node.op, cur, nxt)
        return cur
    return node


def build_query_plan(
    raw_query: str,
    year_from: int,
    year_to: int,
    expand_synonyms: bool = True,
    medicinal_species: Sequence[str] | None = None,
) -> Dict[str, Any]:
    raw_ast = parse_boolean_query(raw_query)
    final_ast = simplify_ast(
        expand_plant_synonyms(raw_ast, medicinal_species=medicinal_species) if expand_synonyms else raw_ast
    )
    pos_terms = list(dict.fromkeys(t.strip() for t in extract_positive_terms(final_ast) if t.strip()))
    neg_terms = list(dict.fromkeys(t.strip() for t in extract_negative_terms(final_ast) if t.strip()))
    oa_chunks = compile_openalex_chunks(final_ast, max_or_terms=10)
    return {
        "raw_query": raw_query,
        "year_from": year_from,
        "year_to": year_to,
        "expand_synonyms": expand_synonyms,
        "ast": final_ast.to_dict(),
        "positive_terms": pos_terms,
        "negative_terms": neg_terms,
        "compiled": {
            "wos": compile_wos(final_ast, year_from, year_to),
            "pubmed": compile_pubmed(final_ast, year_from, year_to),
            "openalex": compile_openalex(final_ast),
            "openalex_chunks": oa_chunks,
            "biorxiv_europepmc": compile_europepmc_biorxiv(final_ast, year_from, year_to),
            "biorxiv_api_category": "plant_biology (local AST filter)",
        },
    }
