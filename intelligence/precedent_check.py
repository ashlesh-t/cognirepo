# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
intelligence/precedent_check.py — grounded pushback (COGNIREPO-704).

Before implementing a non-trivial instruction, check whether it contradicts a recorded
decision or a CLAUDE.md invariant, and if so surface the conflict with a citation and a
concrete alternative — instead of silently complying. NEVER auto-blocks: this is advisory
only, same as the existing Gate 1/Gate 2 review model in skill.md §F — the human's final call
still stands.

Two independent checks, both rule-based (no ML, matching classifier.py's own philosophy):

1. Invariants — a small, structured, machine-checkable registry mirroring CLAUDE.md's "Key
   rules" (today unstructured prose that nothing can cross-reference programmatically).
   Conservative regex triggers: both a "doing this" cue and a topic cue must match, so a
   merely-informational question ("what model does COMPLEX use?") never fires.

2. Decisions — only even looked at when the instruction itself contains a reversal/negation
   cue ("instead of", "replace", "stop using", ...); an ordinary request never triggers a
   decision search at all. When a cue is present, the closest-matching recorded decision (via
   the same BM25 machinery search_episodes()/find_consolidation_candidates() already use) is
   surfaced as a citation — this is a low-recall, low-false-positive design deliberately: the
   risk of an over-eager "well actually" on a routine ask outweighs catching every possible
   reversal.

   A second, equally narrow path covers prohibitive decisions ("never use global state",
   "don't add new dependencies"): when an instruction opens by proposing to do something
   ("add a module-level cache") and that thing matches the decision's forbidden phrase, the
   decision is surfaced too. Only decisions phrased as a prohibition take part, and the match
   needs either shared content words or a shared entry in _CONCEPTS (#556).
"""
from __future__ import annotations

import re

# ── invariants registry (COGNIREPO-704) ────────────────────────────────────────
# Mirrors CLAUDE.md's "Key rules" section. Keep both in sync when either changes.
_INVARIANTS: list[dict] = [
    {
        "name": "model_names_only_in_classifier",
        "citation": "CLAUDE.md — “Model names only in intelligence/orchestrator/classifier.py. "
                     "No hardcoding elsewhere.”",
        "related_defect": "COGNIREPO-700-D01",
        "description": (
            "Hardcoding a model-ID literal outside classifier.py violates this repo's "
            "invariant — exactly the pattern COGNIREPO-700-D01 found and fixed at 4 "
            "sites (model_adapters/*.py, key_probes.py, router.py)."
        ),
        "alternative": (
            "Import the model ID from classifier.py's DEFAULT_MODELS_BY_PROVIDER or "
            "ADAPTER_STANDALONE_DEFAULTS instead of hardcoding it."
        ),
        # Both a hardcoding-intent cue AND a model-ID-shaped token must match —
        # an informational question about models never fires this.
        "intent_pattern": re.compile(
            r"\b(hardcod\w*|hard.code\w*|literal\s+default|inline\s+default|"
            r"default\s*=|defaults?\s+\S+\s+to\s+[\"']?(claude|gemini|gpt|grok)-|"
            r"don'?t\s+(bother\s+)?import\w*\s+from\s+classifier)\b", re.IGNORECASE,
        ),
        "topic_pattern": re.compile(
            r"\b(claude|gemini|gpt|grok)-[a-z0-9][a-z0-9.-]*\b", re.IGNORECASE,
        ),
    },
    {
        "name": "retrieval_only_via_hybrid",
        "citation": "CLAUDE.md — “intelligence/retrieval/hybrid.py owns all retrieval. "
                     "Never call FAISS or the graph directly from tools.”",
        "related_defect": None,
        "description": "Calling FAISS or the knowledge graph directly from a tool bypasses hybrid.py.",
        "alternative": "Route the new retrieval logic through intelligence/retrieval/hybrid.py instead.",
        "intent_pattern": re.compile(
            r"\b(call|query|hit|use)\s+(faiss|the\s+graph)\s+direct\w*\b|"
            r"\bbypass\w*\s+hybrid\b", re.IGNORECASE,
        ),
        "topic_pattern": re.compile(r"\b(tool|tools)\b", re.IGNORECASE),
    },
    {
        "name": "tools_stateless_single_entry_point",
        "citation": "CLAUDE.md — “Tools in interface/tools/ are the single entry point. "
                     "Stateless, no cross-tool calls.”",
        "related_defect": None,
        "description": "A tool that calls another tool directly, or keeps mutable state, violates this invariant.",
        "alternative": "Move the shared logic into a data/intelligence-layer function both tools call, rather than one tool calling another.",
        "intent_pattern": re.compile(
            r"\b(tool|function)\s+(that\s+)?calls?\s+(another|other)\s+tool\b|"
            r"\bstateful\s+tool\b|\bglobal\s+state\s+in\s+(a\s+)?tool\b", re.IGNORECASE,
        ),
        "topic_pattern": re.compile(r"\binterface/tools\b|\btool\b", re.IGNORECASE),
    },
    {
        "name": "storage_under_cognirepo",
        "citation": "CLAUDE.md — “All storage lives under .cognirepo/ in the project root” "
                     "(with documented exceptions: cross-agent handoff, org graph, insights reports).",
        "related_defect": None,
        "description": "Writing persistent state outside .cognirepo/ (without it being one of the documented exceptions) violates this invariant.",
        "alternative": "Store under .cognirepo/ — or if this is a cross-agent handoff / org-graph / insights-report case, check CLAUDE.md's documented exceptions first.",
        "intent_pattern": re.compile(
            r"\b(store|write|save|persist)\w*\s+.{0,40}\b(outside|not\s+under|elsewhere\s+than)\s+\.cognirepo\b",
            re.IGNORECASE,
        ),
        "topic_pattern": re.compile(r".", re.IGNORECASE),  # intent_pattern alone is specific enough
    },
]

# ── decision contradiction check ────────────────────────────────────────────────
# Deliberately narrow: only even search past decisions when the instruction itself signals a
# reversal/replacement. An ordinary request never reaches the BM25 search at all — the
# strongest available guard against false positives on routine asks (AC2).
_REVERSAL_CUES = re.compile(
    r"\b(instead\s+of|instead|replace\w*|switch\s+(?:away\s+from|to)|stop\s+using|remove\w*|"
    r"drop\w*|avoid\w*|don\'?t\s+use|do\s+not\s+use|no\s+longer\s+use|abandon\w*|"
    r"migrate\s+(?:away\s+)?from)\b",
    re.IGNORECASE,
)


# ── prohibitive-decision check (#556) ─────────────────────────────────────────
# A decision takes part only when its summary opens with a prohibition. What follows the
# cue (and an optional verb) is the decision's forbidden phrase, and only its head is the
# forbidden thing: "never add print statements to the MCP server" forbids "print statements",
# and "never use pickle, use JSON" forbids "pickle" (the approved alternative is not part of it).
_PROPOSE_VERBS = (
    "add", "use", "store", "introduce", "create", "keep", "put", "make", "cache", "save",
    "implement", "write", "build", "move", "set", "define", "switch", "enable", "register",
    "persist", "share", "hold", "wrap", "convert", "turn", "rely", "call", "import", "load",
    "log", "hardcode", "commit", "expose", "send",
)
_IRREGULAR_FORMS = {
    "make": ("made",), "build": ("built",), "hold": ("held",), "keep": ("kept",),
    "write": ("wrote", "written"), "send": ("sent",),
}


def _inflections(verb: str) -> set[str]:
    """The forms a decision is worded with: "use" -> use, uses, used, using (#581 review)."""
    forms = {verb, verb + "s", verb + "es", verb + "ed", verb + "ing", *_IRREGULAR_FORMS.get(verb, ())}
    if verb.endswith("e"):
        forms |= {verb + "d", verb[:-1] + "ing"}
    if verb.endswith("y"):
        forms |= {verb[:-1] + "ies", verb[:-1] + "ied"}
    if re.fullmatch(r"[^aeiou]*[aeiou][^aeiouwxy]", verb):  # set -> setting, wrap -> wrapped
        forms |= {verb + verb[-1] + "ing", verb + verb[-1] + "ed"}
    return forms


_VERB_WORDS = frozenset(form for verb in _PROPOSE_VERBS for form in _inflections(verb))
_VERB_FORMS = r"(?:" + "|".join(sorted(_VERB_WORDS, key=len, reverse=True)) + r")"
_PROHIBITION = re.compile(
    r"^\s*(?:never|don\'?t|do\s+not|must\s+not|should\s+not|shouldn\'?t|avoid|no|stop)\s+"
    r"(?:(?P<verb>" + _VERB_FORMS + r")\s+(?:(?:to|on|in)\s+)?)?"
    r"(?P<phrase>.+)$",
    re.IGNORECASE,
)
# The instruction must open by proposing an action, so "don't add global state" (which agrees
# with the decision) and questions ("why do we avoid global state?") never match.
_ACTION_START = re.compile(
    r"^\s*(?:(?:please|just|let\'?s|let\s+us|we\s+should|i\s+want\s+to)\s+)*"
    r"(?:" + "|".join(_PROPOSE_VERBS) + r")\b",
    re.IGNORECASE,
)
# The instruction's opening word, for a decision worded with a verb that is not in
# _PROPOSE_VERBS: "never obfuscate error messages" is contradicted by an instruction that
# opens with the same verb, "obfuscate the error messages" (#581 review).
_LEAD_WORD = re.compile(
    r"^\s*(?:(?:please|just|let\'?s|let\s+us|we\s+should|i\s+want\s+to)\s+)*([A-Za-z][\w-]*)\b",
    re.IGNORECASE,
)
# Where the forbidden thing ends: a clause break, the approved alternative ("..., use JSON",
# "... instead"), a reason, or the first preposition. A break word only counts as a whole word
# ("in-memory caches" is not cut at "in") and never at the very start of the phrase.
_BREAK = r"(?<![\w-])(?:{})(?![\w-])"
_ALTERNATIVE_WORDS = "but|instead|because|since|unless|except|use|using|prefer|rather"
_PREPOSITIONS = ("to|in|into|inside|within|on|at|from|for|across|between|with|via|over|under|"
                 "throughout|outside")
_PHRASE_END = re.compile(
    r"[,;:!?()]|\.(?!\w)|\s[-\u2013\u2014]\s|" + _BREAK.format(_ALTERNATIVE_WORDS + "|" + _PREPOSITIONS + "|when|where|if"),
    re.IGNORECASE,
)
# The clause of the forbidden phrase that concepts are read from: up to a clause break, the
# approved alternative or a reason, so "never use pickle, use a global cache" is not global state.
_CLAUSE_END = re.compile(
    r"[,;:!?()]|\.(?!\w)|\s[-\u2013\u2014]\s|" + _BREAK.format(_ALTERNATIVE_WORDS),
    re.IGNORECASE,
)
_PREPOSITION = re.compile(r"^(?:" + _PREPOSITIONS + r")$", re.IGNORECASE)


def _cut(text: str, pattern: "re.Pattern[str]") -> tuple[str, str, str]:
    """Split ``text`` at the first match of ``pattern`` past its start: (head, break, rest)."""
    text = text.strip()
    for m in pattern.finditer(text):
        if m.start() > 0:
            return text[:m.start()], m.group(0).strip(), text[m.end():]
    return text, "", ""


# A forbidden term preceded by one of these (within _NEGATION_WINDOW words) is being kept
# out, not proposed: "store it in the context, not in a global variable".
_NEGATORS = frozenset({"not", "never", "without", "no", "avoid", "avoiding", "instead", "rather",
                       "nor", "dont", "don't", "stop", "remove", "removing", "drop", "eliminate"})
_NEGATION_WINDOW = 4
# Curated synonym groups for ideas that are routinely paraphrased with no shared words. A
# decision and an instruction that each mention a term of the same group match. Terms are
# regular expressions; keep them specific: "module-level" only counts before a state-like
# noun, so "add a module-level docstring" is not global state.
_STATE_NOUN = (r"(?:[\w-]+\s+)?(?:cache|state|variable|dict|dictionary|registry|instance|object|"
               r"singleton|counter|list|map|store|config|connection|session|client|buffer|pool)s?")
_CONCEPTS: dict[str, tuple[str, ...]] = {
    "global_state": (
        r"global\s+(?:state|variables?|caches?|config|instances?|registry|counters?|dict|"
        r"dictionary|maps?|sessions?|clients?|connections?|pool)",
        r"globals",
        r"module[- ]level\s+" + _STATE_NOUN,
        r"module[- ]wide\s+" + _STATE_NOUN,
        r"process[- ]wide\s+" + _STATE_NOUN,
        r"singletons?",
    ),
}
_CONCEPT_PATTERNS = {
    name: re.compile(r"\b(?:" + "|".join(terms) + r")\b", re.IGNORECASE)
    for name, terms in _CONCEPTS.items()
}
_STOPWORDS = frozenset({"the", "and", "for", "any", "all", "new", "with", "into", "from", "our", "this",
                        "that", "its", "their", "more", "some"})
# A dotted name such as yaml.load or os.system is one word, so "don't use yaml.load" forbids
# yaml.load and not yaml (#581 review); a sentence's final dot is not part of a word.
_WORD = re.compile(r"[\w'-]+(?:\.[\w'-]+)*")
# Scope words that only mean "anywhere": "never use pickle in this codebase" names no place.
_GENERIC_SCOPES = frozenset({"project", "codebase", "repo", "repository", "code", "source",
                             "anything", "anywhere", "everywhere", "app", "application", "here",
                             "general", "production", "prod"})


def _norm(word: str) -> str:
    """Lower-case and fold singular and plural to one key (#581 reviews).

    A final ``s`` (not ``ss``/``us``/``is``), then a final ``e``, are dropped and a final ``y``
    becomes ``i``, so cache/caches, cookie/cookies, dependency/dependencies, class/classes and
    size/sizes each meet on one key.
    """
    word = word.lower().strip("'-")
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    if len(word) > 3 and word.endswith("y"):
        word = word[:-1] + "i"
    return word


def _content_words(text: str) -> set[str]:
    """Content words of a decision's phrase. Words that can also be verbs stay: the leading
    verb is already stripped by _PROHIBITION, so "cache" in "don't add a cache" is the noun."""
    return {_norm(w) for w in _WORD.findall(text) if len(w) >= 3 and w.lower() not in _STOPWORDS}


def _forbidden_words(phrase: str) -> set[str]:
    """Content words of the forbidden thing at the head of ``phrase``."""
    return _content_words(_cut(phrase, _PHRASE_END)[0])


def _forbidden_context(phrase: str) -> set[str]:
    """Content words of the place the forbidden thing must not go: "in config files" -> {config, file}."""
    _, brk, rest = _cut(phrase, _PHRASE_END)
    if not _PREPOSITION.match(brk):
        return set()
    return _content_words(_cut(rest, _CLAUSE_END)[0]) - {_norm(w) for w in _GENERIC_SCOPES}


def _action_end(instruction: str, decision_verb: str = "") -> int | None:
    """Where the instruction's opening verb ends, or None when it does not open with an action.

    A proposing verb always counts. ``decision_verb`` is the decision's own leading verb when it
    is not one of those ("hardcode" in "never hardcode API keys"), and an instruction that
    opens with that same word counts too.
    """
    start = _ACTION_START.search(instruction)
    if start:
        return start.end()
    lead = _LEAD_WORD.match(instruction)
    if lead and decision_verb and lead.group(1).lower() == decision_verb.lower():
        return lead.end()
    return None


def _instruction_words(instruction: str, end: int | None = None) -> list[str]:
    """The instruction's words after its opening verb, so "cache the results" does not offer
    the noun "cache" (#581 review). Empty when the instruction does not open with an action."""
    if end is None:
        end = _action_end(instruction)
    if end is None:
        return []
    return [w.lower() for w in _WORD.findall(instruction[end:])]


def _negated(words: list[str], index: int) -> bool:
    """Whether the word at ``index`` follows a negator within the window."""
    before = words[max(0, index - _NEGATION_WINDOW):index]
    return any(w in _NEGATORS or w.endswith("n't") for w in before)


def _proposes_words(instruction: str, wanted: set[str], end: int | None = None) -> bool:
    """Every forbidden word appears in the instruction, and not only under a negation."""
    words = _instruction_words(instruction, end)
    normed = [_norm(w) for w in words]
    if not wanted or not wanted <= set(normed):
        return False
    first = min(wanted, key=normed.index)
    return any(not _negated(words, i) for i, w in enumerate(normed) if w == first)


def _names_place(instruction: str, context: set[str], end: int | None) -> bool:
    """The instruction names one of the decision's place words, and not only under a
    negation: "write logs to stderr, not stdout" does not name stdout (#581 review)."""
    words = _instruction_words(instruction, end)
    return any(_norm(w) in context and not _negated(words, i) for i, w in enumerate(words))


def _proposed_concepts(text: str) -> set[str]:
    """Concept groups mentioned in ``text`` at least once without a negation before them."""
    found = set()
    for name, pattern in _CONCEPT_PATTERNS.items():
        for match in pattern.finditer(text):
            words = [w.lower() for w in _WORD.findall(text[:match.end()])]
            start = len(_WORD.findall(text[:match.start()]))
            if not _negated(words, start):
                found.add(name)
                break
    return found


def _concepts(text: str) -> set[str]:
    return {name for name, pattern in _CONCEPT_PATTERNS.items() if pattern.search(text)}


def _decision_summary(entry: dict) -> str:
    return (entry.get("metadata") or {}).get("summary") or entry.get("event", "")


def _decision_conflict(entry: dict, matched_by: str, description: str) -> dict:
    summary = _decision_summary(entry)
    rationale = str((entry.get("metadata") or {}).get("rationale") or "").strip()
    citation = f"record_decision id={entry.get('id')}: {summary[:200]}"
    if rationale:
        citation += f" — because: {rationale[:200]}"
    return {
        "type": "decision",
        "episode_id": entry.get("id"),
        "matched_by": matched_by,
        "citation": citation,
        "rationale": rationale,
        "description": description,
        "suggested_alternative": _SUGGESTED_ALTERNATIVE,
    }


# Decisions live in the episodic log and cannot be retired (supersede_learning only covers the
# vector and learning stores), so the advice must not promise that recording a new one silences
# the old one (#581 review).
_SUGGESTED_ALTERNATIVE = (
    "If this is intentional, record the new decision with record_decision so its rationale is on "
    "file; the old decision stays in the episodic log and will still be cited for similar "
    "requests. If not, the original decision's rationale may still apply."
)


def _prohibition_matches(instruction: str, decisions: list[dict]) -> list[dict]:
    """Prohibitive decisions whose forbidden thing the instruction proposes to do."""
    lead = _LEAD_WORD.match(instruction)
    if not lead:
        return []
    proposed = _proposed_concepts(instruction)
    matches = []
    for entry in decisions:
        found = _PROHIBITION.match(_decision_summary(entry))
        if not found:
            continue
        phrase = found.group("phrase")
        decision_verb = ""
        if not found.group("verb"):
            # "never hardcode API keys": a leading word the instruction opens with too is the
            # decision's verb, not part of the forbidden thing.
            head = re.match(r"([A-Za-z][\w-]*)\s+(\S.*)$", phrase)
            if head and head.group(1).lower() == lead.group(1).lower():
                decision_verb, phrase = head.group(1), head.group(2)
        end = _action_end(instruction, decision_verb)
        if end is None:
            continue
        clause = _cut(phrase, _CLAUSE_END)[0]
        wanted = _forbidden_words(phrase)
        context = _forbidden_context(phrase)
        # A decision that names a place is about where: "never store API keys in config files"
        # leaves "store API keys in the keyring" and "store the API keys" alone. The instruction
        # must then name the place too, not negated, whatever the length of the head, and this
        # holds for concept matches as well (#581 reviews).
        if context and not _names_place(instruction, context, end):
            continue
        if _proposes_words(instruction, wanted, end) or proposed & _concepts(clause):
            matches.append(entry)
    return matches


def _check_invariants(instruction: str) -> list[dict]:
    conflicts = []
    for inv in _INVARIANTS:
        if inv["intent_pattern"].search(instruction) and inv["topic_pattern"].search(instruction):
            conflicts.append({
                "type": "invariant",
                "name": inv["name"],
                "citation": inv["citation"],
                "related_defect": inv["related_defect"],
                "description": inv["description"],
                "suggested_alternative": inv["alternative"],
            })
    return conflicts


def _check_decisions(instruction: str) -> list[dict]:
    from data.memory.episodic_memory import _load_readonly, _build_bm25, _tokenize  # pylint: disable=import-outside-toplevel

    reversal = bool(_REVERSAL_CUES.search(instruction))
    # Any instruction that opens with a word may contradict a decision worded with that same
    # verb ("never obfuscate ..."); _prohibition_matches decides per decision.
    if not reversal and not _LEAD_WORD.match(instruction):
        return []

    data = _load_readonly()
    decisions = [e for e in data if (e.get("metadata") or {}).get("type") == "decision"]
    if not decisions:
        return []

    conflicts: list[dict] = []
    if reversal:
        bm25, _event_ids = _build_bm25(decisions)
        tokens = _tokenize(instruction)
        if bm25 is not None and tokens:
            scores = bm25.get_scores(tokens)
            best_pos = max(range(len(scores)), key=lambda i: scores[i])
            if scores[best_pos] > 0:
                conflicts.append(_decision_conflict(
                    decisions[best_pos], "reversal",
                    "This instruction contains a reversal/replacement cue and closely matches a "
                    "previously recorded decision — confirm this is an intentional supersession, "
                    "not an accidental contradiction.",
                ))

    seen = {c["episode_id"] for c in conflicts}
    for entry in _prohibition_matches(instruction, decisions):
        if entry.get("id") in seen:
            continue
        seen.add(entry.get("id"))
        conflicts.append(_decision_conflict(
            entry, "prohibition",
            "This instruction proposes something a previously recorded decision rules out — "
            "confirm this is an intentional supersession, not an accidental contradiction.",
        ))
    return conflicts


def check_precedent(instruction: str) -> dict:
    """
    Check `instruction` against recorded decisions and CLAUDE.md invariants before it's
    implemented. ALWAYS advisory — never blocks, never raises on a conflict; a human/agent
    still makes the final call (skill.md §F Gate 1/Gate 2 model).

    Returns: {"conflicts": [...], "advisory": True}
    `conflicts` is empty (not omitted) when there's nothing to flag — explicit "checked,
    found nothing" rather than silence, so a caller can distinguish "not checked" from
    "checked, clean".
    """
    conflicts: list[dict] = []
    conflicts.extend(_check_invariants(instruction))
    try:
        conflicts.extend(_check_decisions(instruction))
    except Exception:  # pylint: disable=broad-except
        pass  # a broken decision search must never block the (always-advisory) check itself
    return {"conflicts": conflicts, "advisory": True}
