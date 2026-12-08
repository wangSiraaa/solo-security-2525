"""Frozen-basis check: a late weighing receipt can substantiate a held failure.

This check intentionally depends only on the original diagnostic channel.  It is
the regression that must keep passing while the separate locker-evidence feature
is developed on top of the frozen baseline.
"""

from diag import Console, Outcome, PublicEvent, Status, StepTable, encode_frame


table = StepTable()
table.register_in_order(["weighing", "sorting"])
press = Console(table)

# A downstream failure arrives first. It cannot be called the first definite
# failure until the legally required weighing precursor is present.
press.deliver_frame(encode_frame(PublicEvent("carton-22", "sorting", Outcome.FAILURE)))
held = press.report("carton-22")
assert held.status is Status.AWAITING_BASIS
assert held.step == "weighing"
assert held.observed_failure == "sorting"

# The late weighing return receipt resolves the same original order, rather than
# creating a replacement order or hiding the downstream failure.
press.deliver_frame(encode_frame(PublicEvent("carton-22", "weighing", Outcome.SUCCESS)))
resolved = press.report("carton-22")
assert resolved.status is Status.FAILED
assert resolved.step == "sorting"

print("Frozen late-weighing basis: AWAITING_BASIS resolves to the exact sorting failure.")
