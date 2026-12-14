"""Subagent credential leases are bound to child endpoints and released on completion."""

import threading
import unittest
from unittest.mock import MagicMock


def _make_mock_parent(depth=0):
    """Create a mock parent agent with the fields delegate_task expects."""
    parent = MagicMock()
    parent.base_url = "https://openrouter.ai/api/v1"
    parent.api_key="***"
    parent.provider = "openrouter"
    parent.api_mode = "chat_completions"
    parent.model = "anthropic/claude-sonnet-4"
    parent.platform = "cli"
    parent.providers_allowed = None
    parent.providers_ignored = None
    parent.providers_order = None
    parent.provider_sort = None
    parent._session_db = None
    parent._delegate_depth = depth
    parent._active_children = []
    parent._active_children_lock = threading.Lock()
    parent._print_fn = None
    parent.tool_progress_callback = None
    parent.thinking_callback = None
    return parent


class TestChildCredentialLeasing(unittest.TestCase):
    def test_run_single_child_acquires_and_releases_lease(self):
        from agent.subagents.spawn import _run_single_child

        leased_entry = MagicMock()
        leased_entry.id = "cred-b"

        child = MagicMock()
        child._credential_pool = MagicMock()
        child._credential_pool.acquire_lease.return_value = "cred-b"
        child._credential_pool.entries.return_value = [leased_entry]  # bound by leased id, not the shared cursor
        child.run_conversation.return_value = {
            "final_response": "done",
            "completed": True,
            "interrupted": False,
            "api_calls": 1,
            "messages": [],
        }

        result = _run_single_child(
            task_index=0,
            goal="Investigate rate limits",
            child=child,
            parent_agent=_make_mock_parent(),
        )

        self.assertEqual(result["status"], "completed")
        child._credential_pool.acquire_lease.assert_called_once_with()
        child._swap_credential.assert_called_once_with(leased_entry)
        child._credential_pool.release_lease.assert_called_once_with("cred-b")

    def test_run_single_child_releases_lease_after_failure(self):
        from agent.subagents.spawn import _run_single_child

        child = MagicMock()
        child._credential_pool = MagicMock()
        child._credential_pool.acquire_lease.return_value = "cred-a"
        child._credential_pool.current.return_value = MagicMock(id="cred-a")
        child.run_conversation.side_effect = RuntimeError("boom")

        result = _run_single_child(
            task_index=1,
            goal="Trigger failure",
            child=child,
            parent_agent=_make_mock_parent(),
        )

        self.assertEqual(result["status"], "error")
        child._credential_pool.release_lease.assert_called_once_with("cred-a")

    def test_lease_binds_only_an_entry_for_the_child_endpoint(self):
        """#68237: on a mixed same-provider pool the least-leased pick may target another host; the child must end up
        bound to the entry for its own base_url, with the wrong-host lease released."""
        from agent.credential_pool import CredentialPool, PooledCredential
        from agent.subagents.child_run import _lease_child_credential

        azure = "https://res.cognitiveservices.azure.com/openai/v1"
        def _entry(eid, url):
            return PooledCredential(provider="openai", id=eid, label=eid, auth_type="api_key", priority=0,
                                    source=f"env:{eid}", access_token=f"key-{eid}", base_url=url)
        pool = CredentialPool("openai", [_entry("pub", "https://api.openai.com/v1"), _entry("az", azure)])
        pool.acquire_lease("az")  # tilt least-leased selection toward the public entry
        child = MagicMock(provider="openai", base_url=azure, _credential_pool=pool)

        _pool, lease_id = _lease_child_credential(child)

        self.assertEqual(lease_id, "az")
        self.assertEqual(child._swap_credential.call_args[0][0].base_url, azure)
        self.assertEqual(pool._active_leases, {"az": 2})
