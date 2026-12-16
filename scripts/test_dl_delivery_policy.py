import copy
import unittest
from unittest.mock import patch

from dl_delivery_policy import GSA, IMAGE, PREFIX, extend_approval_scope, verify_runtime


class DeliveryPolicyTest(unittest.TestCase):
    def setUp(self):
        self.policy = {
            "public_url": "https://downloads.example.test",
            "issuers": [
                {"id": "machine", "repositories": ["hub/"], "token_sha256": "machine-test-hash"},
                {"id": "delivery-approval", "repositories": ["hub/", "hotfix/", "tidbx/"],
                 "token_sha256": "approval-test-hash", "max_ttl_seconds": 604800,
                 "allowed_tags": ".+_linux_(amd64|arm64)", "future_option": {"keep": True}},
            ],
        }

    def test_only_approval_repository_scope_changes(self):
        original = copy.deepcopy(self.policy)
        result = extend_approval_scope(self.policy)
        self.assertEqual(self.policy, original)
        self.assertEqual(result["issuers"][0], original["issuers"][0])
        self.assertEqual(result["issuers"][1]["repositories"], ["hub/", "hotfix/", "tidbx/", PREFIX])
        result["issuers"][1]["repositories"].remove(PREFIX)
        self.assertEqual(result, original)

    def test_repeated_update_is_idempotent(self):
        first = extend_approval_scope(self.policy)
        self.assertEqual(extend_approval_scope(first), first)

    def test_missing_or_ambiguous_issuer_is_denied(self):
        for issuers in ([], [self.policy["issuers"][1]] * 2):
            with self.subTest(issuers=len(issuers)), self.assertRaises(ValueError):
                extend_approval_scope({"issuers": issuers})

    def test_incompatible_tag_policy_is_not_silently_widened(self):
        self.policy["issuers"][1]["allowed_tags"] = "v[0-9]+"
        with self.assertRaises(ValueError):
            extend_approval_scope(self.policy)


class RuntimeGateTest(unittest.TestCase):
    def objects(self):
        out = []
        for name in ("dl-management", "dl-public"):
            out.append({"metadata": {"annotations": {"iam.gke.io/gcp-service-account": GSA}}})
            out.append({"metadata": {"generation": 2},
                        "spec": {"replicas": 1, "template": {"spec": {
                            "serviceAccountName": name, "containers": [{"image": IMAGE}]}}},
                        "status": {"observedGeneration": 2, "replicas": 1,
                                   "updatedReplicas": 1, "readyReplicas": 1, "availableReplicas": 1}})
        return out

    def test_checks_are_pinned_to_the_production_cluster(self):
        with patch("dl_delivery_policy.read_json", side_effect=self.objects()) as read:
            verify_runtime()
        for call in read.call_args_list:
            self.assertIn("--context=gke_pingcap-testing-account_us-central1-c_prow", call.args[0])

    def test_old_ready_replica_cannot_satisfy_new_rollout(self):
        objects = self.objects()
        objects[1]["status"]["replicas"] = 2
        with patch("dl_delivery_policy.read_json", side_effect=objects), self.assertRaises(ValueError):
            verify_runtime()

    def test_unrelated_workload_identity_is_denied(self):
        objects = self.objects()
        objects[1]["spec"]["template"]["spec"]["serviceAccountName"] = "unrelated"
        with patch("dl_delivery_policy.read_json", side_effect=objects), self.assertRaises(ValueError):
            verify_runtime()

    def test_non_available_rollout_is_denied(self):
        objects = self.objects()
        objects[1]["status"]["availableReplicas"] = 0
        with patch("dl_delivery_policy.read_json", side_effect=objects), self.assertRaises(ValueError):
            verify_runtime()


if __name__ == "__main__":
    unittest.main()
