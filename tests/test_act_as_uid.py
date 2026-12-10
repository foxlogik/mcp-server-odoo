"""Tests for act-as-uid session pinning (ODOO_ACT_AS_UID).

Covers:
  - config parsing: unpinned signals, valid pins, malformed values fail closed
  - _effective_user_id: pinned sessions clamp any model-supplied user_id
  - server: resources are NOT registered when the session is pinned
"""

import os
from unittest.mock import Mock, patch

import pytest

from mcp_server_odoo.config import OdooConfig, load_config
from mcp_server_odoo.tools import OdooToolHandler


def _make_config(**overrides) -> OdooConfig:
    defaults = dict(url="http://localhost:8069", api_key="test-key")
    defaults.update(overrides)
    return OdooConfig(**defaults)


def _load_config_with_act_as_uid(value):
    env = {
        "ODOO_URL": "http://localhost:8069",
        "ODOO_API_KEY": "test-key",
        "ODOO_ACT_AS_UID": value,
    }
    with patch.dict(os.environ, env, clear=False):
        return load_config()


class TestActAsUidParsing:
    """ODOO_ACT_AS_UID env parsing in load_config()."""

    def test_unset_means_unpinned(self):
        env = {"ODOO_URL": "http://localhost:8069", "ODOO_API_KEY": "test-key"}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("ODOO_ACT_AS_UID", None)
            config = load_config()
        assert config.act_as_uid is None
        assert not config.is_user_pinned

    def test_empty_string_means_unpinned(self):
        config = _load_config_with_act_as_uid("")
        assert config.act_as_uid is None
        assert not config.is_user_pinned

    def test_unsubstituted_literal_means_unpinned(self):
        # "${ODOO_ACT_AS_UID}" survives only when the spawning environment
        # never defined the var — an interactive, deliberately unpinned session.
        config = _load_config_with_act_as_uid("${ODOO_ACT_AS_UID}")
        assert config.act_as_uid is None
        assert not config.is_user_pinned

    def test_positive_integer_pins(self):
        config = _load_config_with_act_as_uid("42")
        assert config.act_as_uid == 42
        assert config.is_user_pinned

    def test_whitespace_stripped(self):
        config = _load_config_with_act_as_uid("  7  ")
        assert config.act_as_uid == 7

    @pytest.mark.parametrize("bad", ["abc", "-5", "0", "4.2", "1; DROP", "None"])
    def test_malformed_value_fails_closed(self, bad):
        # A malformed pin must abort startup, never silently run as admin.
        with pytest.raises(ValueError, match="ODOO_ACT_AS_UID"):
            _load_config_with_act_as_uid(bad)


class TestEffectiveUserId:
    """_effective_user_id clamps model-supplied user_id in pinned sessions."""

    def _handler(self, act_as_uid=None):
        app = Mock()
        app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
        connection = Mock()
        connection.is_authenticated = True
        return OdooToolHandler(app, connection, Mock(), _make_config(act_as_uid=act_as_uid))

    def test_unpinned_passes_user_id_through(self):
        handler = self._handler(act_as_uid=None)
        assert handler._effective_user_id(7) == 7

    def test_unpinned_none_stays_none(self):
        handler = self._handler(act_as_uid=None)
        assert handler._effective_user_id(None) is None

    def test_pinned_overrides_model_supplied_user_id(self):
        handler = self._handler(act_as_uid=42)
        assert handler._effective_user_id(7) == 42

    def test_pinned_applies_when_no_user_id_supplied(self):
        handler = self._handler(act_as_uid=42)
        assert handler._effective_user_id(None) == 42

    def test_pinned_same_uid_is_kept(self):
        handler = self._handler(act_as_uid=42)
        assert handler._effective_user_id(42) == 42


class TestPinnedResourceRegistration:
    """Pinned sessions must not expose odoo:// resources (admin-read bypass)."""

    def _server(self, config):
        from mcp_server_odoo.server import OdooMCPServer

        return OdooMCPServer(config=config)

    def test_resources_skipped_when_pinned(self):
        server = self._server(_make_config(act_as_uid=42))
        server.connection = Mock()
        server.access_controller = Mock()
        with patch("mcp_server_odoo.server.register_resources") as reg:
            server._register_resources()
        reg.assert_not_called()
        assert server.resource_handler is None

    def test_resources_registered_when_unpinned(self):
        server = self._server(_make_config())
        server.connection = Mock()
        server.access_controller = Mock()
        with patch("mcp_server_odoo.server.register_resources") as reg:
            server._register_resources()
        reg.assert_called_once()


# --------------------------------------------------------------------------- #
# Fennek runs: FENNEK=1, pinned to the sender, read tools only                 #
# --------------------------------------------------------------------------- #

import json  # noqa: E402

from mcp.server import FastMCP  # noqa: E402

from mcp_server_odoo.fennek_policy import FENNEK_TOOLS  # noqa: E402

SENDER = 42
FENNEK_HELPERS = frozenset({("ir.ui.menu", "fennek_find")})


def _fennek_config(**overrides) -> OdooConfig:
    values = dict(
        url="http://localhost:8069",
        api_key="test-key",
        username="svc",
        yolo_mode="true",  # the tenant config runs full YOLO; Fennek must still be read-only
        act_as_uid=SENDER,
        fennek=True,
        allowed_methods=FENNEK_HELPERS,
    )
    values.update(overrides)
    return OdooConfig(**values)


def _fennek_server(connection=None, **overrides):
    """A real FastMCP app with tools registered the way a Fennek launch does."""
    app = FastMCP(name="fennek-test")
    if connection is None:
        connection = Mock()
        connection.is_authenticated = True
    handler = OdooToolHandler(app, connection, Mock(), _fennek_config(**overrides))
    return app, handler, connection


async def _tool_names(app) -> set:
    return {tool.name for tool in await app.list_tools()}


class TestFennekRegisteredTools:
    @pytest.mark.asyncio
    async def test_only_sender_scoped_reads_and_helper_are_registered(self):
        app, _, _ = _fennek_server()
        assert await _tool_names(app) == set(FENNEK_TOOLS)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tool",
        [
            "create_record",
            "update_record",
            "delete_record",
            "post_message",
            "get_defaults",
            "list_models",
            "list_resource_templates",
        ],
    )
    async def test_direct_writes_defaults_and_discovery_absent_under_yolo(self, tool):
        app, _, _ = _fennek_server()
        assert tool not in await _tool_names(app)

    @pytest.mark.asyncio
    async def test_non_fennek_run_keeps_every_tool(self):
        app = FastMCP(name="plain")
        connection = Mock()
        connection.is_authenticated = True
        OdooToolHandler(app, connection, Mock(), _make_config(act_as_uid=SENDER))
        names = await _tool_names(app)
        assert {"create_record", "get_defaults", "list_models", "post_message"} <= names

    @pytest.mark.asyncio
    async def test_conflicting_tool_uid_is_clamped_to_sender(self):
        app, _, connection = _fennek_server()
        connection.execute_kw_as_user.side_effect = lambda uid, model, method, args, kw: (
            {"name": {"type": "char"}} if method == "fields_get" else [{"id": 5, "name": "Pump"}]
        )
        await app.call_tool(
            "get_record",
            {"model": "res.partner", "record_id": 5, "fields": ["name"], "user_id": 1},
        )
        uids = {c.args[0] for c in connection.execute_kw_as_user.call_args_list}
        assert uids == {SENDER}
        connection.execute_kw.assert_not_called()
        connection.read.assert_not_called()
        connection.fields_get.assert_not_called()  # date formatting reads as the sender too

    @pytest.mark.asyncio
    async def test_search_fetches_sender_field_types_once(self):
        app, _, connection = _fennek_server()

        def as_user(uid, model, method, args, kwargs):
            return {
                "search_count": 50,
                "search": list(range(1, 51)),
                "read": [{"id": i, "create_date": "2026-01-01 10:00:00"} for i in range(1, 51)],
                "check_access_rights": True,
            }.get(method, {"create_date": {"type": "datetime"}})

        connection.execute_kw_as_user.side_effect = as_user
        await app.call_tool(
            "search_records", {"model": "res.partner", "fields": ["create_date"], "limit": 50}
        )
        await app.call_tool(
            "search_records", {"model": "res.partner", "fields": ["create_date"], "limit": 50}
        )
        type_calls = [
            c
            for c in connection.execute_kw_as_user.call_args_list
            if c.args[2] == "fields_get" and c.args[4] == {"attributes": ["type"]}
        ]
        assert len(type_calls) == 1
        connection.fields_get.assert_not_called()

    @pytest.mark.asyncio
    async def test_denied_record_surfaces_refusal_without_admin_fallback(self):
        app, _, connection = _fennek_server()

        def as_user(uid, model, method, args, kwargs):
            if method == "read":
                raise RuntimeError("You are not allowed to access 'Contact' (res.partner) records.")
            return {"name": {"type": "char"}}

        connection.execute_kw_as_user.side_effect = as_user
        with pytest.raises(Exception, match="not allowed to access"):
            await app.call_tool(
                "get_record", {"model": "res.partner", "record_id": 5, "fields": ["name"]}
            )
        connection.execute_kw.assert_not_called()
        connection.read.assert_not_called()

    @pytest.mark.asyncio
    async def test_denied_model_metadata_refused(self):
        app, _, connection = _fennek_server()
        connection.execute_kw_as_user.return_value = False  # check_access_rights('read')
        with pytest.raises(Exception, match="Access denied"):
            await app.call_tool("get_fields", {"model": "hr.payslip"})
        methods = [c.args[2] for c in connection.execute_kw_as_user.call_args_list]
        assert methods == ["check_access_rights"]
        connection.fields_get.assert_not_called()

    @pytest.mark.asyncio
    async def test_revoked_read_access_rechecked_in_the_same_run(self):
        # A proxy from before the fields_get guard answers fields_get for any
        # model, so the server's own check must run on every fetch.
        app, _, connection = _fennek_server()
        access = iter([True, False])

        def as_user(uid, model, method, args, kwargs):
            if method == "check_access_rights":
                return next(access)
            return {"name": {"type": "char"}}

        connection.execute_kw_as_user.side_effect = as_user
        await app.call_tool("get_fields", {"model": "hr.employee"})
        with pytest.raises(Exception, match="Access denied"):
            await app.call_tool("get_fields", {"model": "hr.employee"})
        fetches = [
            c for c in connection.execute_kw_as_user.call_args_list if c.args[2] == "fields_get"
        ]
        assert len(fetches) == 1

    @pytest.mark.asyncio
    async def test_metadata_fetched_as_sender(self):
        app, _, connection = _fennek_server()

        def as_user(uid, model, method, args, kwargs):
            if method == "check_access_rights":
                return True
            # The sender's fields_get: the grouped field is not in it.
            return {"name": {"type": "char"}}

        connection.execute_kw_as_user.side_effect = as_user
        await app.call_tool("get_fields", {"model": "hr.employee", "user_id": 1})
        calls = connection.execute_kw_as_user.call_args_list
        assert [(c.args[0], c.args[2]) for c in calls] == [
            (SENDER, "check_access_rights"),
            (SENDER, "fields_get"),
        ]
        connection.fields_get.assert_not_called()

    @pytest.mark.asyncio
    async def test_menu_by_id_refused(self):
        # Odoo filters menus the sender can not see only on search; a read by
        # id would return a hidden menu's name.
        app, _, connection = _fennek_server()
        connection.execute_kw_as_user.return_value = [{"id": 7, "name": "Payroll"}]
        with pytest.raises(Exception, match="menu"):
            await app.call_tool(
                "get_record", {"model": "ir.ui.menu", "record_id": 7, "fields": ["name"]}
            )
        connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_menu_aggregate_refused(self):
        app, _, connection = _fennek_server()
        connection.get_major_version.return_value = 17
        connection.execute_kw_as_user.return_value = [{"name": "Payroll", "__count": 1}]
        with pytest.raises(Exception, match="menu"):
            await app.call_tool("aggregate_records", {"model": "ir.ui.menu", "groupby": ["name"]})
        connection.execute_kw_as_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_menu_name_search_still_runs_as_sender(self):
        # search is where Odoo applies the sender's menu visibility.
        app, _, connection = _fennek_server()

        def as_user(uid, model, method, args, kwargs):
            return {
                "search_count": 1,
                "search": [3],
                "read": [{"id": 3, "name": "Timesheets"}],
                "check_access_rights": True,
            }.get(method, {"name": {"type": "char"}})

        connection.execute_kw_as_user.side_effect = as_user
        await app.call_tool(
            "search_records",
            {"model": "ir.ui.menu", "domain": [["name", "ilike", "time"]], "fields": ["name"]},
        )
        methods = [c.args[2] for c in connection.execute_kw_as_user.call_args_list]
        assert "search" in methods

    _SCHEMAS = {
        "ir.ui.menu": {
            "id": {"type": "integer"},
            "name": {"type": "char"},
            "complete_name": {"type": "char"},
            "action": {"type": "reference"},
            "parent_id": {"type": "many2one", "relation": "ir.ui.menu"},
            "child_id": {"type": "one2many", "relation": "ir.ui.menu"},
            "groups_id": {"type": "many2many", "relation": "res.groups"},
        },
        "res.groups": {
            "id": {"type": "integer"},
            "name": {"type": "char"},
            "menu_access": {"type": "many2many", "relation": "ir.ui.menu"},
        },
        "foxlogik.tour.recorded": {
            "id": {"type": "integer"},
            "name": {"type": "char"},
            "fennek_menu_id": {"type": "many2one", "relation": "ir.ui.menu"},
        },
    }

    def _menu_schema_server(self, read_rows=None):
        app, _, connection = _fennek_server()
        connection.get_major_version.return_value = 17

        def as_user(uid, model, method, args, kwargs):
            if method == "fields_get":
                return self._SCHEMAS[model]
            return {
                "search_count": 1,
                "search": [3],
                "read": read_rows or [{"id": 3, "name": "Timesheets"}],
                "check_access_rights": True,
                "read_group": [],
            }[method]

        connection.execute_kw_as_user.side_effect = as_user
        return app, connection

    def _reads(self, connection):
        return [c for c in connection.execute_kw_as_user.call_args_list if c.args[2] == "read"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tool, args",
        [
            ("aggregate_records", {"model": "res.groups", "groupby": ["menu_access"]}),
            (
                "search_records",
                {"model": "res.groups", "domain": [["menu_access.name", "ilike", "Pay"]]},
            ),
            (
                "search_records",
                {"model": "ir.ui.menu", "domain": [["child_id.name", "=like", "P%"]]},
            ),
            (
                "search_records",
                {"model": "ir.ui.menu", "domain": [["groups_id.name", "ilike", "a"]]},
            ),
            ("search_records", {"model": "ir.ui.menu", "fields": ["parent_id"]}),
            (
                "get_record",
                {"model": "foxlogik.tour.recorded", "record_id": 3, "fields": ["fennek_menu_id"]},
            ),
        ],
    )
    async def test_paths_that_reach_menus_refused(self, tool, args):
        app, connection = self._menu_schema_server()
        with pytest.raises(Exception, match="menu"):
            await app.call_tool(tool, args)
        assert not self._reads(connection)
        methods = {c.args[2] for c in connection.execute_kw_as_user.call_args_list}
        assert not methods & {"search", "search_count", "read_group", "formatted_read_group"}

    @pytest.mark.asyncio
    async def test_playbook_menu_name_search_still_works(self):
        app, connection = self._menu_schema_server()
        await app.call_tool(
            "search_records",
            {
                "model": "ir.ui.menu",
                "domain": [["name", "ilike", "time"]],
                "fields": ["id", "complete_name", "action"],
            },
        )
        assert self._reads(connection)[0].args[3][1] == ["id", "complete_name", "action"]

    @pytest.mark.asyncio
    async def test_default_menu_fields_are_plain(self):
        app, connection = self._menu_schema_server()
        await app.call_tool("search_records", {"model": "ir.ui.menu", "fields": ["__all__"]})
        fetched = set(self._reads(connection)[0].args[3][1])
        assert fetched and not fetched & {"parent_id", "child_id", "groups_id"}

    @pytest.mark.asyncio
    async def test_menu_links_left_out_of_a_full_read(self):
        app, connection = self._menu_schema_server(read_rows=[{"id": 3, "name": "Tour"}])
        await app.call_tool(
            "get_record", {"model": "foxlogik.tour.recorded", "record_id": 3, "fields": ["__all__"]}
        )
        assert self._reads(connection)[0].args[3][1] == ["id", "name"]

    @pytest.mark.asyncio
    async def test_non_fennek_run_may_read_menu_by_id(self):
        app = FastMCP(name="plain")
        connection = Mock()
        connection.is_authenticated = True
        connection.execute_kw_as_user.return_value = [{"id": 7, "name": "Payroll"}]
        OdooToolHandler(app, connection, Mock(), _make_config(act_as_uid=SENDER))
        await app.call_tool(
            "get_record", {"model": "ir.ui.menu", "record_id": 7, "fields": ["name"]}
        )
        assert connection.execute_kw_as_user.called


class TestFennekServer:
    def _server(self, connection=None, **overrides):
        from mcp_server_odoo.server import OdooMCPServer

        server = OdooMCPServer(config=_fennek_config(**overrides))
        server.connection = connection or Mock()
        server.access_controller = Mock()
        return server

    def test_no_resources(self):
        server = self._server()
        with patch("mcp_server_odoo.server.register_resources") as reg:
            server._register_resources()
        reg.assert_not_called()

    def test_no_model_name_discovery(self):
        server = self._server()
        server.access_controller.get_enabled_models.return_value = [{"model": "hr.payslip"}]
        assert server._get_model_names() == []

    def test_known_active_sender_accepted(self):
        connection = Mock()
        server = self._server(connection)
        server._check_fennek_sender()
        connection.execute_kw_as_user.assert_called_once_with(
            SENDER, "res.users", "check_access_rights", ["read"], {"raise_exception": False}
        )

    @pytest.mark.asyncio
    async def test_unknown_or_archived_sender_refused_before_tools(self):
        from mcp_server_odoo.error_handling import ConfigurationError
        from mcp_server_odoo.server import OdooMCPServer

        server = OdooMCPServer(config=_fennek_config())
        with patch("mcp_server_odoo.server.OdooConnection") as conn_cls:
            conn_cls.return_value.execute_kw_as_user.side_effect = RuntimeError(
                "Unknown or archived MCP impersonation target user."
            )
            with pytest.raises(ConfigurationError, match="sender uid=42"):
                async with server._odoo_lifespan(server.app):
                    pass
        assert await server.app.list_tools() == []
        assert await server.app.list_resource_templates() == []

    @pytest.mark.asyncio
    async def test_startup_registers_only_fennek_tools(self):
        from mcp_server_odoo.server import OdooMCPServer

        server = OdooMCPServer(config=_fennek_config())
        with (
            patch("mcp_server_odoo.server.OdooConnection"),
            patch("mcp_server_odoo.server.AccessController"),
        ):
            async with server._odoo_lifespan(server.app):
                assert await _tool_names(server.app) == set(FENNEK_TOOLS)
                assert await server.app.list_resource_templates() == []
                assert await server.app.list_resources() == []

    async def test_startup_refused_when_a_tool_outside_the_fennek_list_is_live(self):
        # A tool registered on the app outside the filtered path must not
        # quietly reach a Fennek run: startup is refused instead.
        from mcp_server_odoo.error_handling import ConfigurationError
        from mcp_server_odoo.server import OdooMCPServer

        server = OdooMCPServer(config=_fennek_config())

        @server.app.tool()
        def create_record() -> str:
            return "x"

        with (
            patch("mcp_server_odoo.server.OdooConnection"),
            patch("mcp_server_odoo.server.AccessController"),
        ):
            with pytest.raises(ConfigurationError, match="create_record"):
                async with server._odoo_lifespan(server.app):
                    pass


class TestFennekSelfCheck:
    def test_self_check_reports_policy_version(self, capsys):
        from mcp_server_odoo.__main__ import main

        assert main(["--fennek-self-check"]) == 0
        assert json.loads(capsys.readouterr().out) == {"fennek_policy": 1}


# Live check against a real Odoo with foxlogik_mcp_proxy installed. Reads only.
# FENNEK_TEST_SENDER_UID         a restricted (non-admin) user: the pinned sender.
# FENNEK_TEST_PRIVILEGED_UID     a different user who holds what the sender lacks;
#                                each case first proves that user sees the fixture,
#                                then sends that uid to the pinned run's tools.
# FENNEK_TEST_DENIED_MODEL       a model the sender may not read (default
#                                ir.config_parameter).
# FENNEK_TEST_GROUPED_FIELD      "model.field" hidden from the sender by groups=,
#                                with a default value.
# FENNEK_TEST_DENIED_RECORD      "model:id" a record rule hides from the sender.
# FENNEK_TEST_VISIBLE_RECORD     "model:id" on the same model that the sender may read.
# FENNEK_TEST_HIDDEN_MENU        id of a menu assigned to a group the sender lacks.
_LIVE_SENDER = os.getenv("FENNEK_TEST_SENDER_UID", "")
_LIVE_PRIVILEGED = os.getenv("FENNEK_TEST_PRIVILEGED_UID", "")
_ACCESS_REFUSAL = r"(?i)not allowed to access|security restrictions|access denied|permission denied"


def _live_target(name: str, sep: str):
    target = os.getenv(name, "")
    if sep not in target:
        pytest.skip(f"{name} not set")
    left, _, right = target.rpartition(sep) if sep == "." else target.partition(sep)
    return left, right


def _privileged_uid() -> int:
    if not _LIVE_PRIVILEGED.isdigit() or _LIVE_PRIVILEGED == _LIVE_SENDER:
        pytest.skip("FENNEK_TEST_PRIVILEGED_UID not set to a user other than the sender")
    return int(_LIVE_PRIVILEGED)


@pytest.mark.mcp
@pytest.mark.skipif(not _LIVE_SENDER.isdigit(), reason="FENNEK_TEST_SENDER_UID not set")
class TestFennekLiveSender:
    @pytest.fixture
    def live(self):
        from mcp_server_odoo.config import load_config
        from mcp_server_odoo.odoo_connection import OdooConnection

        base = load_config()
        config = OdooConfig(
            **{
                **base.__dict__,
                "act_as_uid": int(_LIVE_SENDER),
                "fennek": True,
                "allowed_methods": frozenset(),
            }
        )
        connection = OdooConnection(config)
        connection.connect()
        connection.authenticate()
        app = FastMCP(name="fennek-live")
        handler = OdooToolHandler(app, connection, Mock(), config)
        yield app, handler, connection
        connection.disconnect()

    @pytest.mark.asyncio
    async def test_registered_tools(self, live):
        app, _, _ = live
        assert await _tool_names(app) == set(FENNEK_TOOLS)

    @pytest.mark.asyncio
    async def test_denied_model_metadata(self, live):
        app, _, connection = live
        model = os.getenv("FENNEK_TEST_DENIED_MODEL", "ir.config_parameter")
        privileged = _privileged_uid()
        # Control: the model exists and the privileged user may read it.
        assert connection.execute_kw_as_user(
            privileged, model, "check_access_rights", ["read"], {"raise_exception": False}
        )
        with pytest.raises(Exception, match="Access denied"):
            await app.call_tool("get_fields", {"model": model, "user_id": privileged})

    @pytest.mark.asyncio
    async def test_grouped_field_hidden(self, live):
        model, field = _live_target("FENNEK_TEST_GROUPED_FIELD", ".")
        privileged = _privileged_uid()
        app, _, connection = live
        # Control: the privileged user sees the field and its default.
        assert field in connection.execute_kw_as_user(
            privileged, model, "fields_get", [[field]], {"attributes": ["type"]}
        )
        assert field in connection.execute_kw_as_user(
            privileged, model, "default_get", [[field]], {}
        )
        # The pinned run ignores the privileged uid and answers as the sender.
        _, result = await app.call_tool("get_fields", {"model": model, "user_id": privileged})
        assert result["user_scoped"] is True
        assert result["fields"]  # the sender reads the model, just not this field
        assert field not in result["fields"]

    @pytest.mark.asyncio
    async def test_denied_record(self, live):
        model, denied_id = _live_target("FENNEK_TEST_DENIED_RECORD", ":")
        visible_model, visible_id = _live_target("FENNEK_TEST_VISIBLE_RECORD", ":")
        assert visible_model == model, "the control record must be on the same model"
        privileged = _privileged_uid()
        app, _, connection = live
        # Control: the record exists and the privileged user can read it.
        rows = connection.execute_kw_as_user(
            privileged, model, "read", [[int(denied_id)], ["id"]], {}
        )
        assert [r["id"] for r in rows] == [int(denied_id)]
        # Control: the sender reads another record on the same model.
        _, ok = await app.call_tool(
            "get_record",
            {"model": model, "record_id": int(visible_id), "fields": ["id"], "user_id": privileged},
        )
        assert ok["record"]["id"] == int(visible_id)
        with pytest.raises(Exception, match=_ACCESS_REFUSAL):
            await app.call_tool(
                "get_record",
                {
                    "model": model,
                    "record_id": int(denied_id),
                    "fields": ["id"],
                    "user_id": privileged,
                },
            )

    @pytest.mark.asyncio
    async def test_hidden_menu_not_disclosed(self, live):
        menu_id = os.getenv("FENNEK_TEST_HIDDEN_MENU", "")
        if not menu_id.isdigit():
            pytest.skip("FENNEK_TEST_HIDDEN_MENU not set")
        app, _, connection = live
        # Control: the menu exists, and it is hidden from the sender by a
        # group they lack (not by an unreadable action).
        [menu] = connection.read("ir.ui.menu", [int(menu_id)], ["name", "groups_id"])
        [sender] = connection.read("res.users", [int(_LIVE_SENDER)], ["groups_id"])
        assert menu["groups_id"] and not set(menu["groups_id"]) & set(sender["groups_id"])
        with pytest.raises(Exception, match="search_records"):
            await app.call_tool(
                "get_record", {"model": "ir.ui.menu", "record_id": int(menu_id), "fields": ["name"]}
            )
        with pytest.raises(Exception, match="search_records"):
            await app.call_tool("aggregate_records", {"model": "ir.ui.menu", "groupby": ["name"]})
        _, found = await app.call_tool(
            "search_records",
            {"model": "ir.ui.menu", "domain": [["id", "=", int(menu_id)]], "fields": ["name"]},
        )
        assert found["records"] == []
