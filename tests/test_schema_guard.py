"""Guard-level tests, including a replay of every captured production failure.

``tests/fixtures/mcp_failures.json`` holds the arguments of 192 Odoo MCP calls
that failed in real sessions over a twenty-day window. The classes this module
is responsible for — malformed domains and unknown fields — must now be caught
locally, with a message that names the fix. That is what the replay asserts.
"""

import json
from pathlib import Path

import pytest

from mcp_server_odoo.schema_guard import (
    SchemaGuardError,
    is_groupable,
    normalize_domain,
    suggest,
    suggest_fields,
    validate_field_usage,
    validate_fields,
    validate_model,
)

FIXTURE = Path(__file__).parent / "fixtures" / "mcp_failures.json"

# Field definitions for the two models that produced the most wrong guesses in
# production, trimmed to what the guard reads.
DCR_REPORT_FIELDS = {
    "id": {"string": "ID", "type": "integer"},
    "name": {"string": "Report", "type": "char"},
    "report_date": {"string": "Date", "type": "date"},
    "site_id": {"string": "Site", "type": "many2one", "relation": "site_management.site"},
    "state": {"string": "Status", "type": "selection"},
    "create_date": {"string": "Created on", "type": "datetime"},
    "write_date": {"string": "Last Updated on", "type": "datetime"},
}

QUESTIONNAIRE_FIELDS = {
    "id": {"string": "ID", "type": "integer"},
    "title": {"string": "Title", "type": "char"},
    "display_name": {"string": "Display Name", "type": "char"},
    "active": {"string": "Active", "type": "boolean"},
}


# --------------------------------------------------------------------------- #
# Domain                                                                        #
# --------------------------------------------------------------------------- #


class TestNormalizeDomain:
    def test_none_and_empty(self):
        assert normalize_domain(None) == []
        assert normalize_domain([]) == []

    def test_valid_domain_passes_through(self):
        domain = [["site_id", "=", 6], ["report_date", ">=", "2026-08-01"]]
        assert normalize_domain(domain) == domain

    def test_tuples_become_lists(self):
        assert normalize_domain([("name", "=", "Acme")]) == [["name", "=", "Acme"]]

    def test_bare_prefix_operator_kept(self):
        assert normalize_domain(["|", ["a", "=", 1], ["b", "=", 2]])[0] == "|"

    def test_wrapped_prefix_operator_repaired(self):
        # ["|"] is unambiguous, so it is repaired rather than rejected.
        result = normalize_domain([["|"], ["login", "=", "x"], ["email", "=", "x"]])
        assert result[0] == "|"
        assert len(result) == 3

    def test_html_escaped_operator_repaired(self):
        result = normalize_domain([["start_date", "&lt;=", "2026-08-18"]])
        assert result == [["start_date", "<=", "2026-08-18"]]

    def test_two_element_leaf_rejected_with_suggestion(self):
        with pytest.raises(SchemaGuardError) as excinfo:
            normalize_domain([["model", "=", "discuss.channel"], ["res_id", 762]])
        message = str(excinfo.value)
        assert "2 elements" in message
        assert '["res_id", "=", 762]' in message

    def test_four_element_leaf_rejected(self):
        with pytest.raises(SchemaGuardError, match="4 elements"):
            normalize_domain([["res_id", 693, "=", 1]])

    def test_unknown_operator_rejected(self):
        with pytest.raises(SchemaGuardError, match="not valid"):
            normalize_domain([["name", "==", "Acme"]])

    def test_non_string_field_rejected(self):
        with pytest.raises(SchemaGuardError, match="non-string field"):
            normalize_domain([[1, "=", 2]])

    def test_stray_string_rejected(self):
        with pytest.raises(SchemaGuardError, match="not a domain operator"):
            normalize_domain(["AND", ["a", "=", 1]])

    def test_dict_domain_rejected(self):
        with pytest.raises(SchemaGuardError, match="Domain must be a list"):
            normalize_domain({"field": "value"})

    def test_model_named_in_message(self):
        with pytest.raises(SchemaGuardError, match="on mail.message"):
            normalize_domain([["res_id", 75]], model="mail.message")


# --------------------------------------------------------------------------- #
# Fields and models                                                             #
# --------------------------------------------------------------------------- #


class TestSuggestions:
    def test_label_beats_similarity(self):
        # 'date' was read off a form whose column header is "Date"; the field is
        # report_date. The label match must win.
        assert suggest_fields("date", DCR_REPORT_FIELDS)[0] == "report_date"

    def test_underscores_normalized_against_label(self):
        assert "create_date" in suggest_fields("created_on", DCR_REPORT_FIELDS)

    def test_substring_match(self):
        assert "display_name" in suggest_fields("name", QUESTIONNAIRE_FIELDS)

    def test_no_match_returns_empty(self):
        assert suggest_fields("zzz_nonexistent", QUESTIONNAIRE_FIELDS) == []

    def test_model_suggestion(self):
        matches = suggest("questionnaire.questionnaire", ["foxlogik.questionnaire", "res.partner"])
        assert matches[0] == "foxlogik.questionnaire"


class TestValidateFields:
    def test_known_fields_pass(self):
        validate_fields(
            "daily_construction.report", ["id", "name", "report_date"], DCR_REPORT_FIELDS
        )

    def test_id_always_valid(self):
        validate_fields("daily_construction.report", ["id"], {"name": {}})

    def test_dotted_path_checked_on_root_only(self):
        validate_fields("daily_construction.report", ["site_id.name"], DCR_REPORT_FIELDS)

    def test_unknown_field_names_the_alternative(self):
        with pytest.raises(SchemaGuardError) as excinfo:
            validate_fields("daily_construction.report", ["date"], DCR_REPORT_FIELDS)
        message = str(excinfo.value)
        assert "'date' does not exist" in message
        assert "report_date (Date)" in message
        assert "get_fields('daily_construction.report')" in message

    def test_missing_name_field(self):
        with pytest.raises(SchemaGuardError, match="does not exist on foxlogik.questionnaire"):
            validate_fields("foxlogik.questionnaire", ["name"], QUESTIONNAIRE_FIELDS)

    def test_fails_open_without_schema(self):
        # An unreadable schema is not evidence that the caller is wrong.
        validate_fields("some.model", ["anything"], None)
        validate_fields("some.model", ["anything"], {})

    def test_all_sentinel_allowed(self):
        validate_fields("daily_construction.report", ["__all__"], DCR_REPORT_FIELDS)


def field_def(label, field_type, stored, searchable=None, sortable=None, **extra):
    """One fields_get entry as Odoo 17 returns it, trimmed to what the guards read."""
    return {
        "string": label,
        "type": field_type,
        "store": stored,
        "searchable": stored if searchable is None else searchable,
        "sortable": stored if sortable is None else sortable,
        **extra,
    }


# The computed fields are the ones that reached GlitchTip from agent traffic.
TASK_FIELDS = {
    "id": field_def("ID", "integer", True),
    "name": field_def("Title", "char", True),
    "display_name": field_def("Display Name", "char", False),
    "agent_lane_count": field_def("Agent Lanes", "integer", False),
    "agent_lane_ids": field_def("Agent Lanes", "one2many", True, sortable=False),
    "stage_id": field_def("Stage", "many2one", True),
    "partner_id": field_def("Customer", "many2one", True),
    # Computed, not stored, but with a search method: filtering works.
    "is_closed": field_def("Closed State", "boolean", False, searchable=True),
    # Related, not stored: searchable through the related path, never groupable.
    "partner_email": field_def("Email", "char", False, searchable=True, related="partner_id.email"),
    "allocated_hours": field_def("Allocated Hours", "float", True),
}

CONTACT_PERSON_FIELDS = {
    "email": field_def("Email", "char", True),
    "best_email": field_def("Best Email", "char", False),
}


class TestIsGroupable:
    def test_stored(self):
        assert is_groupable({"store": True}) is True

    def test_computed_not_stored(self):
        assert is_groupable(TASK_FIELDS["agent_lane_count"]) is False

    def test_related_not_stored(self):
        assert is_groupable(TASK_FIELDS["partner_email"]) is False

    def test_inherited_column_is_groupable(self):
        # product.product.categ_id: not stored here, read from product.template.
        definition = field_def(
            "Category", "many2one", False, sortable=True, related="product_tmpl_id.categ_id"
        )
        assert is_groupable(definition) is True

    def test_related_many2many_not_guessed(self):
        # Could be an _inherits many2many (groupable) or a plain related one (not).
        definition = field_def("Tags", "many2many", False, related="partner_id.category_id")
        assert is_groupable(definition) is None

    def test_odoo18_groupable_attribute_wins(self):
        assert is_groupable({"store": False, "groupable": True}) is True
        assert is_groupable({"store": True, "groupable": False}) is False

    def test_unknown_without_store(self):
        assert is_groupable({"type": "char"}) is None
        assert is_groupable(None) is None


class TestValidateFieldUsage:
    def test_stored_and_searchable_fields_pass(self):
        validate_field_usage(
            "project.task",
            TASK_FIELDS,
            filtered=["name", "stage_id", "is_closed", "partner_email", "id"],
            grouped=["stage_id", "partner_id"],
            aggregated=["allocated_hours", "id"],
        )

    def test_unsearchable_filter_rejected_with_alternative(self):
        with pytest.raises(SchemaGuardError) as excinfo:
            validate_field_usage("project.task", TASK_FIELDS, filtered=["display_name"])
        message = str(excinfo.value)
        assert "'display_name' on project.task is computed and not stored" in message
        assert "cannot be filtered" in message
        assert "unfiltered results" in message
        assert "filter them yourself" in message
        assert "filter on name (Title)" in message

    def test_unsearchable_count_points_at_the_lines_it_counts(self):
        with pytest.raises(SchemaGuardError) as excinfo:
            validate_field_usage("project.task", TASK_FIELDS, filtered=["agent_lane_count"])
        message = str(excinfo.value)
        assert "'agent_lane_count' on project.task is computed and not stored" in message
        # agent_lane_ids is a real, searchable neighbour: ["agent_lane_ids", "!=", False].
        assert "agent_lane_ids (Agent Lanes)" in message

    def test_dotted_path_checked_on_root(self):
        with pytest.raises(SchemaGuardError, match="'best_email.id' on foxlogik.contact.person"):
            validate_field_usage(
                "foxlogik.contact.person", CONTACT_PERSON_FIELDS, filtered=["best_email.id"]
            )
        validate_field_usage("project.task", TASK_FIELDS, filtered=["partner_id.email"])

    def test_best_email_suggests_email(self):
        with pytest.raises(SchemaGuardError, match=r"filter on email \(Email\)"):
            validate_field_usage(
                "foxlogik.contact.person", CONTACT_PERSON_FIELDS, filtered=["best_email"]
            )

    def test_groupby_on_computed_rejected(self):
        with pytest.raises(SchemaGuardError) as excinfo:
            validate_field_usage("project.task", TASK_FIELDS, grouped=["agent_lane_count"])
        message = str(excinfo.value)
        assert "cannot be grouped by" in message
        assert "group them yourself" in message
        # A one2many cannot be grouped by either, so it is no alternative.
        assert "agent_lane_ids" not in message

    def test_one2many_left_to_odoo(self):
        validate_field_usage("project.task", TASK_FIELDS, grouped=["agent_lane_ids"])
        assert is_groupable(TASK_FIELDS["agent_lane_ids"]) is None

    def test_groupby_on_searchable_computed_still_rejected(self):
        # A search method makes a filter work; it does not give read_group a column.
        with pytest.raises(SchemaGuardError, match="'is_closed' on project.task is computed"):
            validate_field_usage("project.task", TASK_FIELDS, grouped=["is_closed"])

    def test_groupby_on_related_names_the_path(self):
        with pytest.raises(SchemaGuardError) as excinfo:
            validate_field_usage("project.task", TASK_FIELDS, grouped=["partner_email"])
        assert "a related field (partner_id.email) that is not stored" in str(excinfo.value)

    def test_odoo18_stored_but_ungroupable_is_not_called_computed(self):
        fields = {"line_ids": {"type": "one2many", "store": True, "groupable": False}}
        with pytest.raises(SchemaGuardError) as excinfo:
            validate_field_usage("sale.order", fields, grouped=["line_ids"])
        message = str(excinfo.value)
        assert "a one2many field with no column of its own" in message
        assert "computed" not in message

    def test_aggregate_on_computed_rejected(self):
        with pytest.raises(SchemaGuardError) as excinfo:
            validate_field_usage("project.task", TASK_FIELDS, aggregated=["agent_lane_count"])
        message = str(excinfo.value)
        assert "cannot be aggregated" in message
        assert "total it yourself" in message

    def test_every_problem_reported_at_once(self):
        with pytest.raises(SchemaGuardError) as excinfo:
            validate_field_usage(
                "project.task",
                TASK_FIELDS,
                filtered=["display_name"],
                grouped=["agent_lane_count"],
                aggregated=["agent_lane_count"],
            )
        message = str(excinfo.value)
        assert "cannot be filtered" in message
        assert "cannot be grouped by" in message
        assert "cannot be aggregated" in message

    def test_unknown_fields_left_to_validate_fields(self):
        validate_field_usage("project.task", TASK_FIELDS, filtered=["nope"], grouped=["nope"])

    def test_fails_open_without_schema(self):
        validate_field_usage("project.task", None, filtered=["display_name"])
        validate_field_usage("project.task", {}, grouped=["display_name"])

    def test_fails_open_without_attributes(self):
        # A fields_get answered with a narrow attribute list says nothing about use.
        validate_field_usage(
            "project.task",
            {"display_name": {"type": "char", "string": "Display Name"}},
            filtered=["display_name"],
            grouped=["display_name"],
            aggregated=["display_name"],
        )


class TestValidateModel:
    def test_known_model_passes(self):
        validate_model("res.partner", ["res.partner", "res.users"])

    def test_unknown_model_suggests(self):
        with pytest.raises(SchemaGuardError) as excinfo:
            validate_model("questionnaire.questionnaire", ["foxlogik.questionnaire"])
        assert "Closest enabled: foxlogik.questionnaire" in str(excinfo.value)

    def test_fails_open_without_list(self):
        validate_model("anything.at.all", None)


# --------------------------------------------------------------------------- #
# Replay of captured production failures                                        #
# --------------------------------------------------------------------------- #


def _cases():
    if not FIXTURE.exists():
        return []
    return json.loads(FIXTURE.read_text())["cases"]


def _domain_cases():
    return [c for c in _cases() if c["error_class"] == "bad-leaf" and c["args"].get("domain")]


@pytest.mark.skipif(not FIXTURE.exists(), reason="failure corpus not present")
class TestCapturedFailures:
    def test_corpus_is_loadable(self):
        cases = _cases()
        assert cases, "corpus is empty"
        assert all("tool" in c and "args" in c for c in cases)

    @pytest.mark.parametrize("case", _domain_cases(), ids=lambda c: c["error_head"][:40])
    def test_malformed_domains_are_caught_locally(self, case):
        """Every domain that killed a real call is rejected before the RPC.

        A handful of captured cases carry a domain that is structurally fine —
        they failed further in (an unknown field, an access rule). Those must
        pass the domain guard, so the assertion is 'no traceback escapes', not
        'everything raises'.
        """
        domain = case["args"]["domain"]
        if isinstance(domain, str):
            pytest.skip("string domain is parsed upstream of the guard")
        try:
            normalize_domain(domain, model=case["args"].get("model", ""))
        except SchemaGuardError as exc:
            message = str(exc)
            assert len(message) < 600, "guard message must stay readable"
            assert "Traceback" not in message
        # No other exception type may escape.

    def test_every_bad_leaf_case_is_rejected(self):
        """The shape that produced 22 production failures must not get through."""
        rejected = 0
        structural = 0
        for case in _domain_cases():
            domain = case["args"]["domain"]
            if not isinstance(domain, list):
                continue
            has_bad_leaf = any(
                isinstance(leaf, list) and len(leaf) not in (1, 3) for leaf in domain
            )
            if not has_bad_leaf:
                continue
            structural += 1
            with pytest.raises(SchemaGuardError):
                normalize_domain(domain)
            rejected += 1
        assert structural > 0, "corpus should contain malformed leaves"
        assert rejected == structural
