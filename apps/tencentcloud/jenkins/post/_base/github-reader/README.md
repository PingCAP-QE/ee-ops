# Tencent Jenkins reader rollout

Only tidb, tiflow and tiflash opt in. The production controller keeps its
existing project roles. Drain staging jobs in these three namespaces or move
them to the staging agent pool before removing staging access.

The reader is reserved and has no Broker grant. Admission permits a tokenless
single-container probe using the pinned inbound image from production.
Ordinary agents keep their current SA and checkout path. The shared controller
still has exec access and can schedule arbitrary jobs. Its identity alone
cannot distinguish a trusted checkout from PR code.

Run `kyverno test tests` here. After deployment verify that staging cannot
create or exec into project Pods and that default jobs still run. Check the
actual agent image digest before using the probe. Review an isolated checkout
template and its output boundary before allowing any short-lived token
projection. Do not grant the reader access or revoke default grants yet.
