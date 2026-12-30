# Output only the reviewed machine grants. This is not a complete tuple-sync snapshot.
def grants($sub; $objects):
  $objects[] |
  {user: ("workload:google/sub/" + $sub), relation: "machine_builder", object: .};

if ($tirelease == $tcms) or ([$tirelease, $tcms] | any(test("^[0-9]+$") | not)) then
  error("Supply distinct numeric Google service account subjects as strings")
else
  [grants($tirelease; ["tibuild_scenario:hotfix", "tibuild_scenario:gsa", "tibuild_scenario:dev", "tibuild_legacy:devbuilds"]),
   grants($tcms; ["tibuild_scenario:dev"])]
end
