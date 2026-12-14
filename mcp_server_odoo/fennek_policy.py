"""The Fennek run policy: what an end-user chat run may reach through this server.

Fennek is the in-app assistant. It answers as the person chatting (the sender)
and only ever *proposes* changes; the app writes them as that person when they
tap confirm. A Fennek run is launched with:

    FENNEK=1                  marks the launch as a Fennek run
    ODOO_ACT_AS_UID=<uid>     the sender every call is pinned to (required)
    ODOO_ALLOWED_METHODS=[…]  JSON list of "model.method" strings the run was
                              granted for call_method ([] denies them all)

A Fennek launch with a missing or malformed pin or policy never starts, so a
run can not fall back to the service account or to an unlimited method list.
"""

import json
import re
from typing import FrozenSet, Optional, Tuple

# Reported by `mcp-server-odoo --fennek-self-check`. The service turns its
# Fennek enforcement on only when the running server reports this version.
FENNEK_POLICY_VERSION = 1

MethodPair = Tuple[str, str]

# The most a Fennek run can ever call through call_method, whatever its
# ODOO_ALLOWED_METHODS lists: the find-it helpers on menus and the CMS reads
# and dry-run proposal. Every helper runs as the sender and only returns what
# that person can see.
FENNEK_METHOD_CEILING: FrozenSet[MethodPair] = frozenset(
    {
        ("ir.ui.menu", "fennek_find"),
        ("ir.ui.menu", "fennek_describe_screen"),
        ("ir.ui.menu", "fennek_show_me"),
        ("ir.ui.menu", "fennek_log_lookup"),
        # CMS reads and the dry-run proposal (foxlogik_cms_ai_tools). Never
        # cms_agent_commit or cms_agent_cancel: the person confirms the card in
        # the app, which commits as them. Fennek itself never commits.
        ("cms.agent.tools", "cms_agent_projects"),
        ("cms.agent.tools", "cms_agent_readiness"),
        ("cms.agent.tools", "cms_agent_blockers"),
        ("cms.agent.tools", "cms_agent_sheet_status"),
        ("cms.agent.tools", "cms_agent_punch_list"),
        ("cms.agent.tools", "cms_agent_lookahead"),
        ("cms.agent.tools", "cms_agent_tag_lookup"),
        ("cms.agent.tools", "cms_agent_propose"),
    }
)

# The only tools registered for a Fennek run: sender-scoped reads plus the
# policy-gated call_method. Left out on purpose:
#   create_record / update_record / delete_record / post_message — Fennek
#       proposes, it never writes directly (whatever ODOO_YOLO says);
#   get_defaults — default_get can return values for fields the sender's
#       groups hide, a read path the field check does not cover;
#   list_models / list_resource_templates — they enumerate models through the
#       service account, not the sender.
# A tool added to the server later stays out of Fennek runs until listed here.
FENNEK_TOOLS: FrozenSet[str] = frozenset(
    {
        "search_records",
        "get_record",
        "get_fields",
        "check_access",
        "aggregate_records",
        "call_method",
    }
)

# Models a Fennek run may reach only through search_records and the helpers.
# Odoo hides menus the sender can not see only when it searches them; a read
# by id or a read_group returns a hidden menu's name all the same.
FENNEK_SEARCH_ONLY_MODELS: FrozenSet[str] = frozenset({"ir.ui.menu"})

# The menu fields a Fennek run may filter on or read: plain values only.
# A relation (parent, children, groups) or a link to menus from any other
# model reaches menus without that search filter, so Fennek never follows one.
FENNEK_MENU_MODEL = "ir.ui.menu"
FENNEK_MENU_FIELDS: Tuple[str, ...] = ("id", "name", "complete_name", "action", "sequence")


def _is_unsubstituted(raw: str) -> bool:
    return raw.startswith("${") and raw.endswith("}")


_MODEL_NAME = re.compile(r"[a-z0-9_]+(\.[a-z0-9_]+)*")


def parse_fennek_flag(raw: Optional[str]) -> bool:
    """FENNEK env value -> bool. Unset, empty or "0" = off.

    Anything else but "1" is refused: a garbled marker must not quietly turn a
    Fennek launch into an unrestricted one. An unsubstituted "${...}" literal
    is refused too, pinned or not: when the launcher substituted nothing, the
    pin's literal is dropped as well, so the run would otherwise start
    unpinned with every tool. A launch that is not a Fennek run leaves the
    marker unset or sets it empty.
    """
    value = (raw or "").strip()
    if _is_unsubstituted(value):
        raise ValueError(f"FENNEK was not substituted ({value!r}); set it to 1, 0 or empty.")
    if not value or value == "0":
        return False
    if value == "1":
        return True
    raise ValueError(f"FENNEK must be 1 or unset, got {value!r}.")


def parse_allowed_methods(raw: Optional[str]) -> Optional[FrozenSet[MethodPair]]:
    """ODOO_ALLOWED_METHODS env value -> set of (model, method), or None when unset.

    None (unset, empty or an unsubstituted literal) keeps the server's own
    call_method allowlist as the only limit. A set, even an empty one, is the
    run's grant: anything not in it is refused.
    """
    value = (raw or "").strip()
    if not value or _is_unsubstituted(value):
        return None
    try:
        items = json.loads(value)
    except json.JSONDecodeError:
        raise ValueError(
            'ODOO_ALLOWED_METHODS must be a JSON list of "model.method" strings.'
        ) from None
    if not isinstance(items, list):
        raise ValueError('ODOO_ALLOWED_METHODS must be a JSON list of "model.method" strings.')
    pairs = set()
    for item in items:
        model, _, method = item.rpartition(".") if isinstance(item, str) else ("", "", "")
        if not _MODEL_NAME.fullmatch(model) or not method.isidentifier():
            raise ValueError(f'ODOO_ALLOWED_METHODS entry {item!r} is not a "model.method" string.')
        pairs.add((model, method))
    return frozenset(pairs)
