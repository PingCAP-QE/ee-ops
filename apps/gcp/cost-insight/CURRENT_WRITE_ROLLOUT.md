# Current cost write operations

See ee-apps `cost-insight/docs/current-refresh-operations.md` for the source and recovery contract.

- Before switching writers, stop conflicting old/manual writers and drain their Jobs, Pods and transactions.
  Old binaries do not honor the current W fence; CronJob suspension does not stop existing children.
- Complete final catch-up and reconcile pending queues, bindings, W controls, leases and unknown-COMMIT receipts.
  A successful bounded recovery call does not prove an empty queue or a complete historical reconciliation.
- Legacy pending work without a current control or persisted replay scope remains blocked.
  Resume its original explicit full-scope command; never fabricate completion or ACK.
- Public daily recovery retains the same frozen input/lookup binding and skips completed days.
- Tencent recovery requires complete raw input; a complete bill-day partition is not whole-usage-day proof.
  Changed protected historical Tencent windows remain blocked without validated complete-W input.
- AWS unmatched resolves active legacy source scopes dynamically and does not itself invoke generic recovery.
  Verify every selected scope has same-account daily recovery; the split daily wrapper covers only its own account.
- Keep the old 04:15 unconditional 31-day rebuild suspended with its original command, image and `old` mode.
  Do not use it as a fallback, enable held GCP/Azure tasks or assume Git templates describe live execution.
- Repair new data forward, not by switching back to old; do not clear state, revoke leases or run parallel repair.
- Dashboard remains in `old` mode: new current publications do not by themselves refresh the old read path.
  Visible costs may therefore lag new writes; do not treat old Dashboard freshness as current-write validation.
