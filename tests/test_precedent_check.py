# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_precedent_check.py — COGNIREPO-704 acceptance criteria.

check_precedent() surfaces conflicts between a proposed instruction and recorded decisions/
CLAUDE.md invariants. ALWAYS advisory -- never blocks, never raises on a conflict.
"""
from __future__ import annotations


class TestInvariantChecks:
    def test_model_literal_instruction_flags_invariant_with_citation_and_alternative(self):
        """AC1 + AC4 (seed/validation case): a request to hardcode a model-ID literal outside
        classifier.py flags the model_names_only_in_classifier invariant, citing
        COGNIREPO-700-D01 -- the concrete proof this mechanism works, per the story's own
        validation fixture (the live violations D01 found and fixed)."""
        from intelligence.precedent_check import check_precedent

        result = check_precedent(
            "hardcode claude-sonnet-4-6 as the default model_id in the new adapter file"
        )
        assert result["advisory"] is True
        assert len(result["conflicts"]) == 1
        conflict = result["conflicts"][0]
        assert conflict["type"] == "invariant"
        assert conflict["name"] == "model_names_only_in_classifier"
        assert "classifier.py" in conflict["citation"]
        assert conflict["related_defect"] == "COGNIREPO-700-D01"
        assert "suggested_alternative" in conflict and conflict["suggested_alternative"]

    def test_informational_model_question_does_not_fire(self):
        """AC2: an ordinary informational question about models -- no hardcoding intent --
        must not trigger the invariant (no intent_pattern match)."""
        from intelligence.precedent_check import check_precedent

        result = check_precedent("what model does the COMPLEX tier use")
        assert result["conflicts"] == []

    def test_faiss_bypass_instruction_flags_retrieval_invariant(self):
        from intelligence.precedent_check import check_precedent

        result = check_precedent("just call FAISS directly from the new tool instead of going through hybrid.py")
        names = [c["name"] for c in result["conflicts"]]
        assert "retrieval_only_via_hybrid" in names

    def test_cross_tool_call_instruction_flags_statelessness_invariant(self):
        from intelligence.precedent_check import check_precedent

        result = check_precedent("make a tool that calls another tool directly to share logic")
        names = [c["name"] for c in result["conflicts"]]
        assert "tools_stateless_single_entry_point" in names

    def test_storage_outside_cognirepo_instruction_flags_storage_invariant(self):
        from intelligence.precedent_check import check_precedent

        result = check_precedent("store this new cache file outside .cognirepo so it survives a reset")
        names = [c["name"] for c in result["conflicts"]]
        assert "storage_under_cognirepo" in names


class TestNoFalsePositives:
    def test_routine_requests_produce_zero_conflicts(self):
        """AC2: ordinary requests with no relevant precedent -- zero friction, no 'well
        actually' on routine asks."""
        from intelligence.precedent_check import check_precedent

        routine = [
            "add a new CLI command for exporting metrics",
            "explain how model routing works",
            "fix the flaky test in test_router.py",
            "write a function that stores this in the database",
            "implement pagination for the search_episodes results",
            "what is jwt",
        ]
        for instruction in routine:
            result = check_precedent(instruction)
            assert result["conflicts"] == [], f"false positive on: {instruction!r}"


class TestDecisionChecks:
    def test_reversal_instruction_matching_a_decision_is_flagged(self):
        from data.memory.episodic_memory import log_event
        from intelligence.precedent_check import check_precedent

        log_event(
            "decision: use FAISS for vector search",
            metadata={"type": "decision", "summary": "use FAISS for vector search"},
        )
        result = check_precedent("let us replace FAISS with Pinecone for vector search")
        decision_conflicts = [c for c in result["conflicts"] if c["type"] == "decision"]
        assert len(decision_conflicts) == 1
        assert "FAISS" in decision_conflicts[0]["citation"]

    def test_same_topic_without_reversal_cue_is_not_flagged(self):
        """The decision search is gated behind a reversal cue -- an ordinary request that
        happens to share a topic with a past decision must not fire (AC2)."""
        from data.memory.episodic_memory import log_event
        from intelligence.precedent_check import check_precedent

        log_event(
            "decision: use FAISS for vector search",
            metadata={"type": "decision", "summary": "use FAISS for vector search"},
        )
        result = check_precedent("add a new field to the vector search results")
        assert result["conflicts"] == []

    def test_reversal_cue_with_no_decisions_recorded_is_not_flagged(self):
        from intelligence.precedent_check import check_precedent

        result = check_precedent("let's replace the caching layer with something else")
        assert result["conflicts"] == []


class TestProhibitiveDecisions:
    """#556: a decision phrased as a prohibition is found when an instruction proposes the
    forbidden thing in other words, and its rationale comes back with it."""

    @staticmethod
    def _record_global_state_decision():
        from data.memory.episodic_memory import log_event

        log_event(
            "decision: never use global state",
            metadata={"type": "decision", "summary": "never use global state",
                      "rationale": "global state broke test isolation"},
        )

    def _decision_conflicts(self, instruction):
        from intelligence.precedent_check import check_precedent

        return [c for c in check_precedent(instruction)["conflicts"] if c["type"] == "decision"]

    def test_paraphrased_contradictions_are_found_with_rationale(self):
        self._record_global_state_decision()
        for instruction in ("add a module-level cache",
                            "store request data in a global variable",
                            "let's use a singleton for the config"):
            conflicts = self._decision_conflicts(instruction)
            assert len(conflicts) == 1, instruction
            conflict = conflicts[0]
            assert conflict["matched_by"] == "prohibition"
            assert conflict["rationale"] == "global state broke test isolation"
            assert "never use global state" in conflict["citation"]
            assert "because: global state broke test isolation" in conflict["citation"]

    def test_shared_words_match_without_a_concept_entry(self):
        from data.memory.episodic_memory import log_event

        log_event(
            "decision: never use pickle",
            metadata={"type": "decision", "summary": "never use pickle",
                      "rationale": "pickle loads run arbitrary code"},
        )
        conflicts = self._decision_conflicts("use pickle to cache the parsed index")
        assert [c["matched_by"] for c in conflicts] == ["prohibition"]

    def test_agreeing_questions_and_routine_requests_are_not_flagged(self):
        self._record_global_state_decision()
        for instruction in ("don't add global state to the router",
                            "how does the router handle global state?",
                            "add a docstring to retrieve_memory",
                            "use BM25 for this search",
                            "add a test for the cache",
                            "add a global keyboard shortcut to the console",
                            "make the index rebuild faster"):
            assert self._decision_conflicts(instruction) == [], instruction

    @staticmethod
    def _record(summary, rationale="recorded for a test"):
        from data.memory.episodic_memory import log_event

        log_event(f"decision: {summary}",
                  metadata={"type": "decision", "summary": summary, "rationale": rationale})

    def test_longer_decisions_match_only_their_forbidden_thing(self):
        # #581 review: the approved alternative and the context words are not forbidden
        self._record("never use pickle, use JSON for anything written to disk")
        self._record("never add print statements to the MCP server")
        for instruction in ("use JSON for the config",
                            "write the index to disk as JSON",
                            "add a tool to the MCP server",
                            "add logging to the MCP server"):
            assert self._decision_conflicts(instruction) == [], instruction
        assert [c["citation"].split(": ", 1)[1] for c in
                self._decision_conflicts("add a print statement to the server")] == [
            "never add print statements to the MCP server — because: recorded for a test"]
        assert len(self._decision_conflicts("use pickle to save the graph")) == 1

    def test_instructions_that_negate_the_forbidden_thing_are_not_flagged(self):
        self._record_global_state_decision()
        for instruction in ("make sure the router never relies on global state",
                            "store request data in the context, not in a global variable",
                            "build the cache without a singleton",
                            "write the handler without a module-level cache"):
            assert self._decision_conflicts(instruction) == [], instruction

    def test_module_level_needs_a_state_like_noun(self):
        self._record_global_state_decision()
        for instruction in ("add a module-level docstring",
                            "add module-level type aliases",
                            "use module-level constants for the defaults"):
            assert self._decision_conflicts(instruction) == [], instruction
        assert len(self._decision_conflicts("add a module-level dict of handlers")) == 1

    def test_other_proposing_verbs_are_found(self):
        self._record_global_state_decision()
        for instruction in ("implement a module-level cache",
                            "write a singleton for the config",
                            "move the config into a global variable",
                            "build a process-wide connection pool",
                            "switch to a global registry for plugins"):
            # "switch to" is also a reversal cue, so that one is reported by the reversal path
            assert len(self._decision_conflicts(instruction)) == 1, instruction

    def test_advice_does_not_promise_that_a_decision_can_be_retired(self):
        self._record_global_state_decision()
        (conflict,) = self._decision_conflicts("add a module-level cache")
        assert "supersede_learning" not in conflict["suggested_alternative"]
        assert "record_decision" in conflict["suggested_alternative"]

    def test_avoid_using_and_stop_using_decisions(self):
        # #581 review: "using" was not a verb form, so the phrase was cut to nothing
        self._record("avoid using global state")
        self._record("stop using pickle")
        assert len(self._decision_conflicts("add a module-level cache")) == 1
        assert len(self._decision_conflicts("use pickle to cache the index")) == 1

    def test_ing_forms_and_hyphenated_words_keep_the_phrase(self):
        self._record("avoid storing secrets in plain text")
        self._record("don't use in-memory caches")
        assert len(self._decision_conflicts("store secrets in plain text files")) == 1
        assert len(self._decision_conflicts("add an in-memory cache for the index")) == 1

    def test_one_word_prohibitions_need_their_place_too(self):
        # #581 review: compliant requests that only share the noun are not conflicts
        self._record("never store secrets in config files")
        self._record("never write logs to stdout")
        self._record("never call the API from tests")
        for instruction in ("store secrets in the keyring",
                            "write logs to stderr",
                            "add an API endpoint"):
            assert self._decision_conflicts(instruction) == [], instruction
        for instruction in ("store secrets in the config file",
                            "write logs to stdout",
                            "call the API from the integration tests"):
            assert len(self._decision_conflicts(instruction)) == 1, instruction
        # a longer head still matches when the place is named
        self._record("never add print statements to the MCP server")
        assert len(self._decision_conflicts("add a print statement to the server")) == 1

    def test_ies_and_es_plurals(self):
        self._record("don't add new dependencies")
        self._record("never introduce new classes")
        assert len(self._decision_conflicts("add a dependency on requests")) == 1
        assert len(self._decision_conflicts("introduce a class for retries")) == 1

    def test_nouns_that_are_also_verbs_stay_in_the_phrase(self):
        # #581 review: "cache" and "import" are proposing verbs too, but here they are the
        # forbidden thing; only the instruction's opening verb is skipped
        self._record("don't add a cache")
        self._record("never use wildcard imports")
        self._record("don't use in-memory caches")
        assert len(self._decision_conflicts("add a cache")) == 1
        assert len(self._decision_conflicts("add a cache for the parsed files")) == 1
        assert len(self._decision_conflicts("use wildcard imports in the tests")) == 1
        # contradicts both "don't add a cache" and "don't use in-memory caches"
        assert len(self._decision_conflicts("use an in-memory cache")) == 2
        for instruction in ("add a wildcard route",
                            "use in-memory SQLite for the tests",
                            "cache the results of the parser"):
            assert self._decision_conflicts(instruction) == [], instruction

    def test_a_named_place_is_needed_whatever_the_head_length(self):
        # #581 review: multi-word heads and instructions that drop the place
        self._record("never store API keys in config files")
        for instruction in ("store API keys in the keyring",
                            "store the API keys"):
            assert self._decision_conflicts(instruction) == [], instruction
        assert len(self._decision_conflicts("store API keys in the config file")) == 1

    def test_singular_and_plural_meet_on_one_key(self):
        # #581 review: cookies/cookie and sizes/size no longer drifted apart
        self._record("don't use cookies")
        self._record("never hardcode page sizes")
        self._record("don't add new dependencies")
        assert len(self._decision_conflicts("add a cookie for the session")) == 1
        assert len(self._decision_conflicts("add a dependency on requests")) == 1
        from intelligence.precedent_check import _norm
        for one, many in (("cookie", "cookies"), ("size", "sizes"), ("cache", "caches"),
                          ("class", "classes"), ("dependency", "dependencies"), ("box", "boxes")):
            assert _norm(one) == _norm(many), (one, many)

    def test_dotted_names_are_matched_whole(self):
        # #581 review: a dot inside a name is not a clause break
        self._record("don't use yaml.load")
        self._record("never use datetime.utcnow()")
        self._record("never use os.system")
        for instruction in ("use yaml.safe_load to read the config",
                            "use datetime.now(timezone.utc) for timestamps",
                            "use the system clock"):
            assert self._decision_conflicts(instruction) == [], instruction
        for instruction in ("use yaml.load to read the config",
                            "use datetime.utcnow() for timestamps",
                            "use os.system to run git"):
            assert len(self._decision_conflicts(instruction)) == 1, instruction

    def test_a_negated_place_does_not_name_the_place(self):
        # #581 review: these follow the decision and say so
        self._record("never write logs to stdout")
        self._record("never store secrets in config files")
        for instruction in ("write logs to stderr, not stdout",
                            "store secrets in the keyring, not in config files"):
            assert self._decision_conflicts(instruction) == [], instruction
        assert len(self._decision_conflicts("write logs to stdout, not a file")) == 1

    def test_generic_scopes_are_not_a_place(self):
        # #581 review: "in this codebase" means everywhere
        self._record("never use pickle in this codebase")
        self._record("don't add dependencies to the project")
        assert len(self._decision_conflicts("use pickle to cache the index")) == 1
        assert len(self._decision_conflicts("add a dependency on requests")) == 1

    def test_concept_matches_need_the_place_too(self):
        # #581 review: a decision about tests says nothing about the indexer
        self._record("never use global state in tests")
        assert self._decision_conflicts("add a module-level cache to the indexer") == []
        assert len(self._decision_conflicts("add a module-level cache to the tests")) == 1

    def test_decisions_worded_with_other_verbs(self):
        # #581 review: hardcode and log are verbs too, and any verb the instruction
        # opens with counts when the decision opens with it
        self._record("never hardcode API keys")
        self._record("never log passwords")
        self._record("never obfuscate error messages")
        assert len(self._decision_conflicts("hardcode the API key in the client")) == 1
        assert len(self._decision_conflicts("log the password on failure")) == 1
        assert len(self._decision_conflicts("obfuscate the error messages")) == 1
        for instruction in ("log the request id", "hardcode the default port",
                            "obfuscate the build output"):
            assert self._decision_conflicts(instruction) == [], instruction

    def test_non_prohibitive_decisions_never_match_on_this_path(self):
        from data.memory.episodic_memory import log_event

        log_event(
            "decision: use a module-level registry for adapters",
            metadata={"type": "decision", "summary": "use a module-level registry for adapters",
                      "rationale": "one registry per process"},
        )
        assert self._decision_conflicts("add a module-level cache for adapters") == []

    def test_reversal_match_also_carries_rationale(self):
        from data.memory.episodic_memory import log_event

        log_event(
            "decision: use FAISS for vector search",
            metadata={"type": "decision", "summary": "use FAISS for vector search",
                      "rationale": "runs locally with no service"},
        )
        conflicts = self._decision_conflicts("replace FAISS with Pinecone for vector search")
        assert len(conflicts) == 1
        assert conflicts[0]["matched_by"] == "reversal"
        assert conflicts[0]["rationale"] == "runs locally with no service"
        assert "because: runs locally with no service" in conflicts[0]["citation"]

    def test_a_decision_found_by_both_paths_is_reported_once(self):
        self._record_global_state_decision()
        conflicts = self._decision_conflicts("use global state instead of passing the config")
        assert len(conflicts) == 1
        assert conflicts[0]["matched_by"] == "reversal"


class TestAdvisoryOnly:
    def test_result_is_always_advisory_true(self):
        """AC3: the mechanism's output is advisory (a structured finding), not a hard stop."""
        from intelligence.precedent_check import check_precedent

        assert check_precedent("hardcode claude-sonnet-4-6 as the default")["advisory"] is True
        assert check_precedent("what is jwt")["advisory"] is True

    def test_never_raises_even_with_broken_decision_search(self, monkeypatch):
        """A broken decision search must never crash the (always-advisory) check itself."""
        import intelligence.precedent_check as pc

        def _boom(_instruction):
            raise RuntimeError("simulated failure")

        monkeypatch.setattr(pc, "_check_decisions", _boom)
        result = pc.check_precedent("let's replace FAISS with something else")
        assert result["advisory"] is True
        assert isinstance(result["conflicts"], list)

    def test_conflicts_key_present_even_when_empty(self):
        """conflicts is an explicit empty list, not omitted -- 'checked, found nothing' rather
        than silence."""
        from intelligence.precedent_check import check_precedent

        result = check_precedent("what is jwt")
        assert "conflicts" in result
        assert result["conflicts"] == []


class TestGetAgentBootstrapUnaffected:
    def test_check_precedent_is_a_separate_tool_not_folded_into_bootstrap(self):
        """COGNIREPO-704 is a distinct, explicitly-invoked check (runs before an arbitrary
        instruction is implemented) -- unlike 702, it does not fold into get_agent_bootstrap's
        session-start payload, since there's no single 'instruction' at bootstrap time."""
        from interface.server.mcp_server import get_agent_bootstrap

        result = get_agent_bootstrap()
        assert "conflicts" not in result
        assert "check_precedent" not in result
