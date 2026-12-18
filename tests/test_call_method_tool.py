"""Tests for the call_method tool (allowlisted model methods)."""

from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler


class TestCallMethodTool:
    """Test the allowlisted call_method tool."""

    @pytest.fixture
    def mock_app(self):
        app = Mock()
        app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
        return app

    @pytest.fixture
    def mock_connection(self):
        conn = Mock()
        conn.is_authenticated = True
        return conn

    @pytest.fixture
    def mock_access_controller(self):
        controller = Mock()
        controller.validate_model_access = Mock()
        return controller

    @pytest.fixture
    def mock_config(self):
        config = Mock()
        config.url = "http://localhost:8069"
        config.fennek = False
        config.allowed_methods = None
        return config

    @pytest.fixture
    def tool_handler(self, mock_app, mock_connection, mock_access_controller, mock_config):
        return OdooToolHandler(mock_app, mock_connection, mock_access_controller, mock_config)

    @pytest.mark.asyncio
    async def test_allowlisted_method_with_user_impersonation(self, tool_handler, mock_connection):
        """An allowlisted method routes through execute_kw_as_user when user_id is given."""
        mock_connection.execute_kw_as_user.return_value = {"exists": True, "model": "project.task"}

        result = await tool_handler._handle_call_method_tool(
            "bpm.process", "get_builder_reference", ["project.task"], None, user_id=7
        )

        assert result["success"] is True
        assert result["result"] == {"exists": True, "model": "project.task"}
        mock_connection.execute_kw_as_user.assert_called_once_with(
            7, "bpm.process", "get_builder_reference", ["project.task"], {}
        )

    @pytest.mark.asyncio
    async def test_allowlisted_method_without_user_uses_admin(self, tool_handler, mock_connection):
        """Without user_id the call goes through execute_kw (admin session)."""
        mock_connection.execute_kw.return_value = {"valid": True}

        result = await tool_handler._handle_call_method_tool(
            "bpm.process", "validate_bpmn_xml", ["<xml/>", "sale.order"], None
        )

        assert result["success"] is True
        mock_connection.execute_kw.assert_called_once_with(
            "bpm.process", "validate_bpmn_xml", ["<xml/>", "sale.order"], {}
        )

    @pytest.mark.asyncio
    async def test_non_allowlisted_method_is_rejected(self, tool_handler, mock_connection):
        """A method not on the allowlist is rejected before any Odoo call."""
        with pytest.raises(ValidationError, match="not callable"):
            await tool_handler._handle_call_method_tool("bpm.process", "unlink", [[1]], None)
        mock_connection.execute_kw.assert_not_called()
        mock_connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_method_on_non_allowlisted_model_is_rejected(self, tool_handler, mock_connection):
        """Even a CRUD method on a model with no allowlist entry is rejected."""
        with pytest.raises(ValidationError, match="not callable"):
            await tool_handler._handle_call_method_tool("res.users", "write", [[1], {}], None)
        mock_connection.execute_kw.assert_not_called()

    @pytest.mark.asyncio
    async def test_args_accepts_json_string(self, tool_handler, mock_connection):
        """args/kwargs may arrive as JSON strings and are coerced to list/dict."""
        mock_connection.execute_kw.return_value = {"process_id": 99}

        await tool_handler._handle_call_method_tool(
            "bpm.process",
            "create_draft_process_from_spec",
            '[{"name": "WF", "model_name": "sale.order"}]',
            None,
        )

        mock_connection.execute_kw.assert_called_once_with(
            "bpm.process",
            "create_draft_process_from_spec",
            [{"name": "WF", "model_name": "sale.order"}],
            {},
        )

    @pytest.mark.asyncio
    async def test_bad_json_args_raises(self, tool_handler):
        """Malformed JSON in args is reported clearly."""
        with pytest.raises(ValidationError, match="not valid JSON"):
            await tool_handler._handle_call_method_tool(
                "bpm.process", "validate_bpmn_xml", "{not json", None
            )

    @pytest.mark.asyncio
    async def test_wrong_args_type_raises(self, tool_handler):
        """args that decode to a non-list are rejected."""
        with pytest.raises(ValidationError, match="must be a list"):
            await tool_handler._handle_call_method_tool(
                "bpm.process", "validate_bpmn_xml", '{"a": 1}', None
            )


class TestCallMethodRunPolicy:
    """ODOO_ALLOWED_METHODS grants and the Fennek ceiling, on exact (model, method) pairs."""

    def _handler(self, fennek=False, allowed_methods=None, act_as_uid=None):
        from mcp_server_odoo.config import OdooConfig

        app = Mock()
        app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
        connection = Mock()
        connection.is_authenticated = True
        access = Mock()
        config = OdooConfig(
            url="http://localhost:8069",
            api_key="k",
            username="svc",
            yolo_mode="true",
            fennek=fennek,
            allowed_methods=allowed_methods,
            act_as_uid=act_as_uid,
        )
        return OdooToolHandler(app, connection, access, config), connection, access

    def _fennek(self, granted):
        return self._handler(fennek=True, allowed_methods=frozenset(granted), act_as_uid=42)

    @pytest.mark.asyncio
    async def test_granted_helper_runs_as_sender(self):
        handler, connection, _ = self._fennek({("ir.ui.menu", "fennek_find")})
        connection.execute_kw_as_user.return_value = []
        await handler._handle_call_method_tool(
            "ir.ui.menu", "fennek_find", ["timesheet"], None, user_id=42
        )
        connection.execute_kw_as_user.assert_called_once_with(
            42, "ir.ui.menu", "fennek_find", ["timesheet"], {}
        )

    @pytest.mark.asyncio
    async def test_caller_context_refused(self):
        # ir.ui.menu.full_list in the context switches off Odoo's menu
        # visibility filter inside the helpers.
        handler, connection, _ = self._fennek({("ir.ui.menu", "fennek_find")})
        with pytest.raises(ValidationError, match="context"):
            await handler._handle_call_method_tool(
                "ir.ui.menu",
                "fennek_find",
                ["payroll"],
                {"context": {"ir.ui.menu.full_list": True}},
                user_id=42,
            )
        connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_fennek_run_may_pass_a_context(self):
        handler, connection, _ = self._handler()
        await handler._handle_call_method_tool(
            "ir.ui.menu", "fennek_find", ["payroll"], {"context": {"lang": "fr_FR"}}, user_id=7
        )
        connection.execute_kw_as_user.assert_called_once()

    @pytest.mark.asyncio
    async def test_empty_policy_denies_every_method(self):
        handler, connection, _ = self._fennek(set())
        for method in (
            "fennek_find",
            "fennek_describe_screen",
            "fennek_show_me",
            "fennek_log_lookup",
        ):
            with pytest.raises(ValidationError, match="not granted"):
                await handler._handle_call_method_tool("ir.ui.menu", method, [], None, user_id=42)
        connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_exact_pair_denial(self):
        # fennek_find is granted; its sibling on the same model is not.
        handler, connection, _ = self._fennek({("ir.ui.menu", "fennek_find")})
        with pytest.raises(ValidationError, match="not granted"):
            await handler._handle_call_method_tool(
                "ir.ui.menu", "fennek_show_me", [1], None, user_id=42
            )
        connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_fennek_ceiling_beats_a_wider_grant(self):
        handler, connection, _ = self._fennek(
            {("bpm.process", "create_draft_process_from_spec"), ("ir.ui.menu", "fennek_find")}
        )
        with pytest.raises(ValidationError, match="not available in this chat"):
            await handler._handle_call_method_tool(
                "bpm.process", "create_draft_process_from_spec", [{}], None, user_id=42
            )
        connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_gap_agent_tools_are_read_as_the_user(self):
        handler, connection, access = self._handler()
        await handler._handle_call_method_tool(
            "gap.agent.tools", "gap_agent_get", ["bid", 5], None, user_id=7
        )
        connection.execute_kw_as_user.assert_called_once_with(
            7, "gap.agent.tools", "gap_agent_get", ["bid", 5], {}
        )
        access.validate_model_access.assert_called_once_with("gap.agent.tools", "read")

    @pytest.mark.asyncio
    async def test_gap_agent_list_has_no_other_method(self):
        handler, connection, _ = self._handler()
        for method in ("create", "write", "_gap_agent_kinds", "gap_agent_approve"):
            with pytest.raises(ValidationError, match="not callable"):
                await handler._handle_call_method_tool("gap.agent.tools", method, [], None)
        connection.execute_kw.assert_not_called()

    @pytest.mark.asyncio
    async def test_gap_agent_tools_stay_outside_the_fennek_ceiling(self):
        handler, connection, _ = self._fennek({("gap.agent.tools", "gap_agent_get")})
        with pytest.raises(ValidationError, match="not available in this chat"):
            await handler._handle_call_method_tool(
                "gap.agent.tools", "gap_agent_get", ["bid", 5], None, user_id=42
            )
        connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_grant_cannot_extend_the_server_allowlist(self):
        handler, connection, _ = self._fennek({("res.users", "write")})
        with pytest.raises(ValidationError, match="not callable"):
            await handler._handle_call_method_tool(
                "res.users", "write", [[1], {}], None, user_id=42
            )
        connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_lookup_log_is_classified_as_write(self):
        handler, connection, access = self._fennek({("ir.ui.menu", "fennek_log_lookup")})
        await handler._handle_call_method_tool(
            "ir.ui.menu", "fennek_log_lookup", ["timesheet", []], None, user_id=42
        )
        access.validate_model_access.assert_called_once_with("ir.ui.menu", "write")

    @pytest.mark.asyncio
    async def test_non_fennek_without_policy_is_unchanged(self):
        handler, connection, _ = self._handler()
        await handler._handle_call_method_tool(
            "bpm.process", "create_draft_process_from_spec", [{}], None
        )
        connection.execute_kw.assert_called_once()

    @pytest.mark.asyncio
    async def test_non_fennek_policy_is_enforced_when_set(self):
        handler, connection, _ = self._handler(
            allowed_methods=frozenset({("bpm.process", "validate_bpmn_xml")})
        )
        with pytest.raises(ValidationError, match="not granted"):
            await handler._handle_call_method_tool(
                "bpm.process", "create_draft_process_from_spec", [{}], None
            )
        await handler._handle_call_method_tool("bpm.process", "validate_bpmn_xml", ["<x/>"], None)
        connection.execute_kw.assert_called_once()
