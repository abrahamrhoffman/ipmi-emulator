"""Exercise the power and provisioning guards without a running VM."""
import unittest
from unittest.mock import patch

from lab import controller as c

NAME = "node-arm-01"


class ControllerTests(unittest.TestCase):
    def test_one_operation_during_inspection(self):
        state = {"provision_state": "manageable", "target_provision_state": "inspecting"}
        with patch.object(c, "ironic", return_value=state), patch.object(c, "ipmi") as send:
            with self.assertRaisesRegex(ValueError, "busy"):
                c.execute(NAME, "power", {"action": "reset"})
            send.assert_not_called()

    def test_failed_inspection_requires_retry_before_cleaning(self):
        failed = {"provision_state": "inspect failed", "inspection_finished_at": "2026-12-01"}
        with patch.object(c, "ironic", return_value=failed) as ironic:
            c.provision(NAME, "deploy")
            self.assertEqual([call.args[1:] for call in ironic.call_args_list],
                             [(), ("enroll",), ("inspect",), ("provide",), ("deploy",)])

    def test_active_disk_is_not_cleaned(self):
        with patch.object(c, "ironic", return_value={"provision_state": "active"}) as ironic:
            c.provision(NAME, "deploy")
            self.assertEqual([call.args[1:] for call in ironic.call_args_list], [(), ("deploy",)])

    def test_bad_boot_value_cannot_set_persistent_override(self):
        with patch.object(c, "ironic", return_value={"provision_state": "active"}), \
                patch.object(c, "ipmi") as send:
            with self.assertRaisesRegex(ValueError, "boolean"):
                c.execute(NAME, "boot", {"target": "pxe", "persistent": "false"})
            send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
