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


class TestDashboardMetricCallMethod:
    """foxlogik.dashboard.metric read methods through call_method (task 5769)."""

    MODEL = "foxlogik.dashboard.metric"
    FILTERS = {
        "company_id": 1,
        "date_from": "2026-01-01",
        "date_to": "2026-12-31",
        "partner_ids": [7, 9],
        "options": {"threshold": 0.8},
    }

    @pytest.fixture
    def mock_connection(self):
        conn = Mock()
        conn.is_authenticated = True
        return conn

    @pytest.fixture
    def tool_handler(self, mock_connection):
        app = Mock()
        app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
        controller = Mock()
        controller.validate_model_access = Mock()
        config = Mock()
        config.url = "http://localhost:8069"
        return OdooToolHandler(app, mock_connection, controller, config)

    async def _call(self, handler, method, args=None, kwargs=None, user_id=None):
        return await handler._handle_call_method_tool(
            self.MODEL, method, args, kwargs, user_id=user_id
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method,args,kwargs",
        [
            ("get_catalog", [], {}),
            ("get_values", [["ar_total", "ap_total"], FILTERS], {}),
            ("get_values", [["ar_total"]], {}),
            ("get_rows", ["ar_total", FILTERS], {"limit": 80, "order": "date desc"}),
            ("get_rows", ["ar_total", {}], {}),
            ("get_drill", ["ar_total", FILTERS], {"point": {"series_index": 0, "data_index": 2}}),
            ("get_drill", ["ar_total", None, None], {}),
        ],
    )
    async def test_allowed_methods_run_as_the_user(
        self, tool_handler, mock_connection, method, args, kwargs
    ):
        """Each dashboard method is allowed and runs under the acting user."""
        mock_connection.execute_kw_as_user.return_value = {"ok": True}

        result = await self._call(tool_handler, method, args, kwargs, user_id=42)

        assert result["success"] is True
        mock_connection.execute_kw_as_user.assert_called_once_with(
            42, self.MODEL, method, args, kwargs
        )
        mock_connection.execute_kw.assert_not_called()

    @pytest.mark.asyncio
    async def test_dashboard_methods_check_read_access_only(self, tool_handler, mock_connection):
        """The access check asks for read, never a write operation."""
        mock_connection.execute_kw.return_value = []
        for method in ("get_catalog", "get_values", "get_rows", "get_drill"):
            args = (
                []
                if method == "get_catalog"
                else ([["ar_total"]] if method == "get_values" else ["ar_total"])
            )
            await self._call(tool_handler, method, args)
            tool_handler.access_controller.validate_model_access.assert_called_with(
                self.MODEL, "read"
            )

    @pytest.mark.asyncio
    async def test_json_string_args_are_accepted(self, tool_handler, mock_connection):
        mock_connection.execute_kw.return_value = {}
        await self._call(tool_handler, "get_values", '[["ar_total"], {"date_from": "2026-01-01"}]')
        mock_connection.execute_kw.assert_called_once_with(
            self.MODEL, "get_values", [["ar_total"], {"date_from": "2026-01-01"}], {}
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["unlink", "write", "create", "_metric_ar_total", "search"])
    async def test_other_methods_are_refused(self, tool_handler, mock_connection, method):
        with pytest.raises(ValidationError, match="not callable"):
            await self._call(tool_handler, method, [])
        mock_connection.execute_kw.assert_not_called()
        mock_connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method,args,kwargs,match",
        [
            ("get_catalog", ["x"], {}, "at most 0 arguments"),
            ("get_values", [], {}, "'keys' must be a list"),
            ("get_values", ["ar_total"], {}, "'keys' must be a list"),
            ("get_values", [["ar_total", 3]], {}, "'keys' must be a list"),
            ("get_values", [["ar_total"], "2026"], {}, "'filters_dict' must be an object"),
            ("get_values", [["ar_total"], {"domain": []}], {}, "unknown keys"),
            ("get_values", [["ar_total"], {"company_id": "1"}], {}, "company_id"),
            ("get_values", [["ar_total"], {"company_id": True}], {}, "company_id"),
            ("get_values", [["ar_total"], {"date_from": "2026-13-01"}], {}, "date_from"),
            ("get_values", [["ar_total"], {"date_to": "01/02/2026"}], {}, "date_to"),
            ("get_values", [["ar_total"], {"partner_ids": [1, "2"]}], {}, "partner_ids"),
            ("get_values", [["ar_total"], {"partner_ids": 5}], {}, "partner_ids"),
            ("get_values", [["ar_total"], {"options": [1]}], {}, "options"),
            ("get_values", [["ar_total"], {}, "extra"], {}, "at most 2 arguments"),
            ("get_values", [["ar_total"]], {"bogus": 1}, "unexpected argument 'bogus'"),
            ("get_values", [["ar_total"]], {"keys": ["x"]}, "'keys' twice"),
            ("get_rows", [], {}, "'key' must be a non-empty string"),
            ("get_rows", [""], {}, "'key' must be a non-empty string"),
            ("get_rows", ["ar_total", {}, 0], {}, "'limit'"),
            ("get_rows", ["ar_total", {}], {"limit": 501}, "'limit'"),
            ("get_rows", ["ar_total", {}], {"limit": "80"}, "'limit'"),
            ("get_rows", ["ar_total", {}, 80, ["date"]], {}, "'order' must be a string"),
            ("get_drill", [["ar_total"]], {}, "'key' must be a non-empty string"),
            ("get_drill", ["ar_total", {}, [0, 2]], {}, "'point' must be an object"),
        ],
    )
    async def test_bad_arguments_are_refused_before_odoo(
        self, tool_handler, mock_connection, method, args, kwargs, match
    ):
        with pytest.raises(ValidationError, match=match):
            await self._call(tool_handler, method, args, kwargs, user_id=42)
        mock_connection.execute_kw.assert_not_called()
        mock_connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_existing_allowlist_is_unchanged(self, tool_handler, mock_connection):
        """Other models get no argument validation and keep their methods."""
        from mcp_server_odoo.tools import METHOD_ARG_VALIDATORS, METHOD_CALL_ALLOWLIST

        assert METHOD_CALL_ALLOWLIST["bpm.process"] == {
            "validate_bpmn_xml",
            "get_builder_reference",
            "create_draft_process_from_spec",
        }
        assert set(METHOD_ARG_VALIDATORS) == {self.MODEL}
        mock_connection.execute_kw.return_value = {}
        await tool_handler._handle_call_method_tool(
            "ir.ui.menu", "fennek_find", ["any", "shape", 1], {"anything": True}
        )
        mock_connection.execute_kw.assert_called_once()
