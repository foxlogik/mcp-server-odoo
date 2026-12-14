"""CMS agent tools (foxlogik_cms_ai_tools, AX1) through call_method."""

from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.fennek_policy import FENNEK_METHOD_CEILING
from mcp_server_odoo.tools import (
    METHOD_CALL_ALLOWLIST,
    METHOD_REQUIRED_OPERATION,
    USER_SCOPED_METHOD_MODELS,
    USER_SCOPED_METHOD_PAIRS,
    OdooToolHandler,
)

CMS_READS = {
    "cms_agent_projects",
    "cms_agent_readiness",
    "cms_agent_blockers",
    "cms_agent_sheet_status",
    "cms_agent_punch_list",
    "cms_agent_lookahead",
    "cms_agent_tag_lookup",
}


def test_allowlist_has_every_cms_tool_and_financials():
    expected = CMS_READS | {"cms_agent_propose", "cms_agent_commit", "cms_agent_cancel"}
    assert METHOD_CALL_ALLOWLIST["cms.agent.tools"] == expected
    assert "mcp_project_financials" in METHOD_CALL_ALLOWLIST["res.users"]


def test_lane_a2_drawing_tag_methods_are_listed_and_need_a_user():
    a2 = {
        "mcp_read_drawing_tags",
        "mcp_classify_tags",
        "mcp_tag_review_summary",
        "mcp_request_read",
        "mcp_env",
        "mcp_system_tags_in_boundary",
    }
    assert a2 <= METHOD_CALL_ALLOWLIST["res.users"]
    assert {("res.users", m) for m in a2} <= USER_SCOPED_METHOD_PAIRS


def test_writes_need_only_read_on_the_tools_model():
    for method in ("cms_agent_propose", "cms_agent_commit", "cms_agent_cancel"):
        assert METHOD_REQUIRED_OPERATION[("cms.agent.tools", method)] == "read"


def test_fennek_ceiling_has_reads_and_propose_but_never_commit():
    for method in CMS_READS | {"cms_agent_propose"}:
        assert ("cms.agent.tools", method) in FENNEK_METHOD_CEILING
    assert ("cms.agent.tools", "cms_agent_commit") not in FENNEK_METHOD_CEILING
    assert ("cms.agent.tools", "cms_agent_cancel") not in FENNEK_METHOD_CEILING
    assert ("res.users", "mcp_project_financials") not in FENNEK_METHOD_CEILING


class TestCmsAgentCallMethod:
    @pytest.fixture
    def handler(self):
        app = Mock()
        app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
        conn = Mock()
        conn.is_authenticated = True
        controller = Mock()
        config = Mock()
        config.url = "http://localhost:8069"
        config.fennek = False
        config.allowed_methods = None
        return OdooToolHandler(app, conn, controller, config), conn

    @pytest.mark.asyncio
    async def test_runs_as_the_user(self, handler):
        tool_handler, conn = handler
        conn.execute_kw_as_user.return_value = {"project": {"id": 14}, "systems": []}
        result = await tool_handler._handle_call_method_tool(
            "cms.agent.tools", "cms_agent_readiness", [14], None, user_id=9
        )
        assert result["success"] is True
        conn.execute_kw_as_user.assert_called_once_with(
            9, "cms.agent.tools", "cms_agent_readiness", [14], {}
        )
        conn.execute_kw.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "model,method",
        [("cms.agent.tools", "cms_agent_propose"), ("res.users", "mcp_project_financials")],
    )
    async def test_refused_without_a_user(self, handler, model, method):
        tool_handler, conn = handler
        with pytest.raises(ValidationError, match="acts for a person"):
            await tool_handler._handle_call_method_tool(model, method, [14], None)
        conn.execute_kw.assert_not_called()
        conn.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_fennek_run_cannot_commit(self, handler):
        tool_handler, conn = handler
        tool_handler.config.fennek = True
        with pytest.raises(ValidationError, match="not available in this chat"):
            await tool_handler._handle_call_method_tool(
                "cms.agent.tools", "cms_agent_commit", [3], None, user_id=9
            )
        conn.execute_kw_as_user.assert_not_called()


def test_lane_a1_tag_review_methods_write_need_a_user_and_stay_out_of_fennek():
    methods = {"dc_accept_one", "dc_accept_many", "dc_reject"}
    assert METHOD_CALL_ALLOWLIST["dc.tag.candidate"] == methods
    for method in methods:
        assert METHOD_REQUIRED_OPERATION[("dc.tag.candidate", method)] == "write"
        assert ("dc.tag.candidate", method) not in FENNEK_METHOD_CEILING
    assert "dc.tag.candidate" in USER_SCOPED_METHOD_MODELS
