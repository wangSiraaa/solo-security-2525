from diag import (
    AccessAction,
    AfterSalesCase,
    AfterSalesDesk,
    Disposition,
    LockerAccessControl,
    LockerEvidencePackage,
    LockerPassageFact,
    NightRetransmission,
    PassageProposition,
    ProofState,
    ScopedNightPolicy,
    SealedWindow,
    Shift,
    ShiftSignOff,
    SignedStep,
    TimeWindow,
    VoucherChasingPolicy,
    VoucherKind,
    WindowState,
)
from diag.night import RestoredReceipt

STATION = "local-station"
LOCKER = "return-locker-3"


def no_observation(receipt, window_id, start, end, missing=()):
    window = TimeWindow(start, end)
    fact = LockerPassageFact(
        receipt_id=receipt,
        station_id=STATION,
        locker_point=LOCKER,
        scope=window,
        proposition=PassageProposition.NOT_OBSERVED,
        proof_state=ProofState.PROVEN,
        pending_reason="",
    )
    state = WindowState.SEALED_COMPLETE if not missing else WindowState.SEALED_INCOMPLETE
    return SealedWindow(
        window_id=window_id,
        station_id=STATION,
        scope=window,
        state=state,
        facts=(fact,),
        missing_receipts=tuple(missing),
    )


def complete_negative_evidence(receipt):
    return LockerEvidencePackage(
        receipt_id=receipt,
        station_id=STATION,
        eligible_scope=TimeWindow(0, 20),
        windows=(
            no_observation(receipt, "w1", 0, 10),
            no_observation(receipt, "w2", 10, 20),
        ),
    )


def incomplete_evidence(receipt):
    return LockerEvidencePackage(
        receipt_id=receipt,
        station_id=STATION,
        eligible_scope=TimeWindow(0, 20),
        windows=(
            no_observation(receipt, "w1", 0, 10),
            no_observation(receipt, "w2", 10, 20, missing=("remote-scan-B",)),
        ),
    )


def legal_passage_evidence(receipt):
    window = TimeWindow(0, 20)
    fact = LockerPassageFact(
        receipt_id=receipt,
        station_id=STATION,
        locker_point=LOCKER,
        scope=window,
        proposition=PassageProposition.PASSED,
        proof_state=ProofState.PROVEN,
    )
    sealed = SealedWindow(
        window_id="w1",
        station_id=STATION,
        scope=window,
        state=WindowState.SEALED_COMPLETE,
        facts=(fact,),
    )
    return LockerEvidencePackage(receipt, STATION, window, (sealed,))


def pending_positive_evidence(receipt):
    window = TimeWindow(0, 20)
    fact = LockerPassageFact(
        receipt_id=receipt,
        station_id=STATION,
        locker_point=LOCKER,
        scope=window,
        proposition=PassageProposition.PASSED,
        proof_state=ProofState.PENDING,
        pending_reason="precursor locker receipt not restored",
        required_receipt="precursor-passage",
    )
    sealed = SealedWindow(
        window_id="w1",
        station_id=STATION,
        scope=window,
        state=WindowState.SEALED_INCOMPLETE,
        facts=(fact,),
        missing_receipts=("precursor-passage",),
    )
    return LockerEvidencePackage(receipt, STATION, window, (sealed,))


def returnable_case(receipt, promised_tonight=False):
    return AfterSalesCase(
        receipt_id=receipt,
        customer_promised_tonight=promised_tonight,
        site_has_custody=True,
        item_is_returnable=True,
    )


def test_complete_sealed_windows_allow_negative_settlement_voucher():
    evidence = complete_negative_evidence("A")
    desk = AfterSalesDesk()

    verdict = evidence.negative_verdict()
    assert verdict is not None
    assert verdict.sealed_window_ids == ("w1", "w2")

    decision = desk.issue_never_passed_voucher(evidence, returnable_case("A"))
    assert decision.disposition is Disposition.CLOSE
    assert decision.voucher_kind is VoucherKind.NEVER_PASSED_SETTLEMENT
    assert decision.can_repromise_locker_to_new_customer is True
    assert decision.missing_receipts == ()


def test_missing_report_is_pending_not_negative_evidence():
    evidence = incomplete_evidence("B")
    desk = AfterSalesDesk()

    assert evidence.negative_verdict() is None
    assert [w.window_id for w in evidence.incomplete_windows] == ["w2"]
    assert evidence.missing_receipts == ("remote-scan-B",)

    decision = desk.decide(evidence, returnable_case("B", promised_tonight=False))
    assert decision.disposition is Disposition.REVIEW_PENDING
    assert decision.voucher_kind is VoucherKind.REVIEW_HOLD
    assert decision.missing_receipts == ("remote-scan-B",)
    assert decision.retain_reservation is False
    assert decision.can_repromise_locker_to_new_customer is False

    try:
        desk.issue_never_passed_voucher(evidence, returnable_case("B"))
    except ValueError as exc:
        assert "cannot sign never-passed settlement" in str(exc)
    else:
        raise AssertionError("missing report must not be turned into a no-passage voucher")


def test_legal_passage_cannot_be_repromised_even_if_another_report_is_late():
    # A proven positive fact and a late/missing report are different facts.
    evidence = legal_passage_evidence("C")
    desk = AfterSalesDesk()
    case = AfterSalesCase(
        receipt_id="C",
        customer_promised_tonight=True,
        site_has_custody=True,
        item_is_returnable=True,
    )

    decision = desk.decide(evidence, case)
    assert decision.disposition is Disposition.PRESERVE_HOLD
    assert decision.voucher_kind is VoucherKind.PRESERVATION_NOTE
    assert decision.legal_passage is not None
    assert decision.legal_passage.is_legal_passage is True
    assert decision.retain_reservation is True
    assert decision.can_repromise_locker_to_new_customer is False

    try:
        desk.issue_never_passed_voucher(evidence, case)
    except ValueError as exc:
        assert "legal passage" in str(exc)
    else:
        raise AssertionError("a legal passage cannot be recast as never passed")


def test_pending_positive_fact_waits_for_precursor_and_preserves_reservation():
    evidence = pending_positive_evidence("D")
    desk = AfterSalesDesk()

    decision = desk.decide(evidence, returnable_case("D", promised_tonight=True))
    assert decision.disposition is Disposition.REVIEW_PENDING
    assert decision.blocked_window_ids == ("w1",)
    assert decision.missing_receipts == ("precursor-passage",)
    assert decision.retain_reservation is True
    assert "precursor receipt" in decision.reason


def test_after_sales_custody_and_returnability_change_the_actual_disposition():
    evidence = complete_negative_evidence("E")
    desk = AfterSalesDesk()

    returnable = desk.decide(evidence, returnable_case("E"))
    assert returnable.disposition is Disposition.CLOSE

    not_returnable = AfterSalesCase(
        receipt_id="E",
        customer_promised_tonight=False,
        site_has_custody=True,
        item_is_returnable=False,
        currently_held=True,
    )
    held = desk.decide(evidence, not_returnable)
    assert held.disposition is Disposition.PRESERVE_HOLD
    assert held.negative_verdict is not None
    assert held.retain_reservation is True
    assert held.can_repromise_locker_to_new_customer is False


def test_missing_custody_forces_preservation_even_when_report_is_merely_late():
    evidence = incomplete_evidence("K")
    no_custody = AfterSalesCase(
        receipt_id="K",
        customer_promised_tonight=False,
        site_has_custody=False,
        item_is_returnable=True,
        currently_held=False,
    )
    decision = AfterSalesDesk().decide(evidence, no_custody)

    assert decision.disposition is Disposition.PRESERVE_HOLD
    assert decision.voucher_kind is VoucherKind.PRESERVATION_NOTE
    assert decision.blocked_window_ids == ("w2",)
    assert decision.missing_receipts == ("remote-scan-B",)
    assert "custody" in decision.reason
    assert decision.can_repromise_locker_to_new_customer is False


def test_negative_and_incomplete_windows_are_listed_separately_in_evidence():
    evidence = incomplete_evidence("F")

    assert [w.window_id for w in evidence.negative_windows] == ["w1"]
    assert [w.window_id for w in evidence.incomplete_windows] == ["w2"]
    assert evidence.negative_verdict() is None


def test_sealed_but_incomplete_window_is_not_treated_as_negative():
    window = TimeWindow(0, 10)
    fact = LockerPassageFact(
        receipt_id="I",
        station_id=STATION,
        locker_point=LOCKER,
        scope=window,
        proposition=PassageProposition.PASSED,
        proof_state=ProofState.PENDING,
        required_receipt="precursor-I",
        pending_reason="precursor receipt is still owed",
    )
    sealed_incomplete = SealedWindow(
        window_id="sealed-but-missing",
        station_id=STATION,
        scope=window,
        state=WindowState.SEALED_INCOMPLETE,
        facts=(fact,),
        missing_receipts=("precursor-I",),
    )
    evidence = LockerEvidencePackage("I", STATION, window, (sealed_incomplete,))

    assert sealed_incomplete.allows_negative_conclusion is False
    assert evidence.negative_windows == ()
    assert evidence.incomplete_windows == (sealed_incomplete,)
    assert evidence.negative_verdict() is None
    assert evidence.missing_receipts == ("precursor-I",)
    assert evidence.pending_positive_facts == (fact,)


def test_gap_between_complete_windows_blocks_negative_verdict():
    evidence = LockerEvidencePackage(
        receipt_id="J",
        station_id=STATION,
        eligible_scope=TimeWindow(0, 20),
        windows=(
            no_observation("J", "w1", 0, 10),
            # No evidence covers [10, 15): a gap is unknown, not absence.
            no_observation("J", "w3", 15, 20),
        ),
    )

    assert [w.window_id for w in evidence.negative_windows] == ["w1", "w3"]
    assert evidence.negative_verdict() is None


def test_windows_that_extend_beyond_eligible_scope_do_not_prove_that_scope():
    evidence = LockerEvidencePackage(
        receipt_id="J2",
        station_id=STATION,
        eligible_scope=TimeWindow(0, 20),
        windows=(
            no_observation("J2", "w1", 0, 10),
            no_observation("J2", "w2", 10, 25),
        ),
    )

    assert evidence.negative_windows
    assert evidence.negative_verdict() is None


def test_restoring_receipt_does_not_by_itself_move_locker_authority():
    old_shift_open = Shift("night-1", STATION, 0)
    old_shift_closed = Shift("night-1", STATION, 0, 10)
    new_shift = Shift("night-2", STATION, 10)
    access = LockerAccessControl()
    access.grant("G", LOCKER, old_shift_open)

    # The restored receipt is a diagnostic fact; no transfer call happened.
    attempt = access.can_act("G", LOCKER, new_shift, AccessAction.PICKUP, moment=11)
    assert attempt.allowed is False
    assert "belongs to shift night-1" in attempt.reason

    # The old shift cannot act after close either, despite still holding authority.
    old_attempt = access.can_act("G", LOCKER, old_shift_closed, AccessAction.PICKUP, moment=11)
    assert old_attempt.allowed is False
    assert "not active" in old_attempt.reason

    # Explicitly moving only the locker-door authority changes the entrance.
    access.transfer("G", LOCKER, new_shift)
    attempt = access.can_act("G", LOCKER, new_shift, AccessAction.PICKUP, moment=11)
    assert attempt.allowed is True

    try:
        access.transfer("missing", LOCKER, new_shift)
    except KeyError as exc:
        assert "no existing locker authority" in str(exc)
    else:
        raise AssertionError("transfer cannot create authority from nothing")


def test_shift_signoff_seals_complete_and_incomplete_windows():
    fact = LockerPassageFact(
        receipt_id="L",
        station_id=STATION,
        locker_point=LOCKER,
        scope=TimeWindow(0, 10),
        proposition=PassageProposition.NOT_OBSERVED,
        proof_state=ProofState.PROVEN,
    )
    complete_shift = Shift("normal", STATION, 0, 10)
    complete = ShiftSignOff(
        window_id="normal-window",
        shift=complete_shift,
        required_steps=("weighing", "sorting", "dispatch"),
        signed_steps=(
            SignedStep("weighing", "weighing-L"),
            SignedStep("sorting", "sorting-L"),
            SignedStep("dispatch", "dispatch-L"),
        ),
    ).seal((fact,))
    assert complete.state is WindowState.SEALED_COMPLETE
    assert complete.allows_negative_conclusion is True

    incomplete = ShiftSignOff(
        window_id="late-receipt-window",
        shift=complete_shift,
        required_steps=("weighing", "sorting", "dispatch"),
        signed_steps=(
            SignedStep("weighing", "weighing-L"),
            SignedStep("dispatch", "dispatch-L"),
        ),
    ).seal((fact,))
    assert incomplete.state is WindowState.SEALED_INCOMPLETE
    assert incomplete.missing_receipts == ("sorting",)
    assert incomplete.allows_negative_conclusion is False

    open_shift = Shift("open", STATION, 0)
    open_signoff = ShiftSignOff("open-window", open_shift, ("weighing",), ())
    try:
        open_signoff.seal(())
    except ValueError as exc:
        assert "still open" in str(exc)
    else:
        raise AssertionError("an open shift cannot produce a sealed window")


def test_closed_shift_cannot_hold_or_use_locker_authority():
    closed = Shift("closed", STATION, 0, 10)
    access = LockerAccessControl()

    try:
        access.grant("H", LOCKER, closed)
    except ValueError as exc:
        assert "closed" in str(exc)
    else:
        raise AssertionError("closed shifts cannot receive locker authority")

    active = Shift("active", STATION, 0)
    access.grant("H", LOCKER, active)
    later_closed = Shift("active", STATION, 0, 20)
    attempt = access.can_act("H", LOCKER, later_closed, AccessAction.SETTLE, moment=21)
    assert attempt.allowed is False
    assert "not active" in attempt.reason


def test_one_night_upload_scoped_policy_closes_a_but_holds_b_reservation():
    evidence_a = complete_negative_evidence("A")
    evidence_b = incomplete_evidence("B")
    packages = {"A": evidence_a, "B": evidence_b}
    items = (
        RestoredReceipt("A", STATION, "local-seal-A"),
        RestoredReceipt(
            "B",
            STATION,
            "remote-scan-B",
            source_station_id="remote-station",
        ),
    )
    night = NightRetransmission(
        batch_id="night-only-upload",
        items=items,
        # The scoped view can still use the locally assembled B package; it is
        # incomplete, so B is held rather than fabricated into a negative result.
        evidence_builder=lambda item: packages[item.receipt_id],
    )
    shift = Shift("night-2", STATION, 20)
    result = night.run(ScopedNightPolicy(), AccessAction.SETTLE, shift, moment=20)

    assert [item.receipt_id for item in result.restored_receipts] == ["A", "B"]
    assert night.processed_ids == ["A"]
    assert [item.receipt_id for item in result.skipped_station_materials] == ["B"]

    decision_a = AfterSalesDesk().decide(evidence_a, returnable_case("A"))
    decision_b_no_promise = AfterSalesDesk().decide(
        evidence_b,
        returnable_case("B", promised_tonight=False),
    )
    decision_b_promised = AfterSalesDesk().decide(
        evidence_b,
        returnable_case("B", promised_tonight=True),
    )
    assert decision_a.disposition is Disposition.CLOSE
    assert decision_b_no_promise.disposition is Disposition.REVIEW_PENDING
    assert decision_b_no_promise.retain_reservation is False
    # If B had promised tonight, the incomplete remote scan keeps its reservation.
    assert decision_b_promised.disposition is Disposition.REVIEW_PENDING
    assert decision_b_promised.retain_reservation is True

    attempt = result.attempts[0]
    assert attempt.receipt_id == "A" and attempt.allowed is False
    # No explicit custody transfer occurred: receipt restoration alone is not access.


def test_voucher_chasing_policy_holds_remote_material_until_station_recheck():
    evidence_a = complete_negative_evidence("A")
    evidence_b = incomplete_evidence("B")
    packages = {"A": evidence_a, "B": evidence_b}
    items = (
        RestoredReceipt(
            "A",
            STATION,
            "local-seal-A",
            source_station_id="remote-station",
        ),
        RestoredReceipt(
            "B",
            STATION,
            "remote-scan-B",
            source_station_id="remote-station",
        ),
    )

    def build_available_evidence(item):
        # Remote material may be physically in the same upload but is not yet
        # available for the voucher-specific station recheck.
        if item.is_remote_material:
            return None
        return packages[item.receipt_id]

    night = NightRetransmission(
        batch_id="night-only-upload",
        items=items,
        evidence_builder=build_available_evidence,
    )
    shift = Shift("night-2", STATION, 20)
    result = night.run(VoucherChasingPolicy(), AccessAction.SETTLE, shift, moment=20)

    # Both receipts were ingested once, but neither can be processed before the
    # corresponding station material is fetched for voucher复查.
    assert night.processed_ids == []
    assert [item.receipt_id for item in result.skipped_station_materials] == ["A", "B"]
    assert result.evidence_by_receipt == {}

    # Compare the scoped policy on the same upload: locally complete A can close.
    scoped = NightRetransmission(
        batch_id="night-only-upload-scoped",
        items=items,
        evidence_builder=lambda item: packages[item.receipt_id],
    )
    scoped_result = scoped.run(ScopedNightPolicy(), AccessAction.SETTLE, shift, moment=20)
    assert scoped.processed_ids == ["A"]
    assert [item.receipt_id for item in scoped_result.skipped_station_materials] == ["B"]


def test_explicit_transfer_makes_the_settlement_entrance_visible_after_same_upload():
    evidence_a = complete_negative_evidence("A")
    item = RestoredReceipt("A", STATION, "local-seal-A")
    new_shift = Shift("night-2", STATION, 20)
    night = NightRetransmission(
        batch_id="with-custody-transfer",
        items=(item,),
        evidence_builder=lambda _: evidence_a,
    )
    from diag.night import AccessGrant

    old_shift = Shift("night-1", STATION, 0)
    night.access.grant("A", LOCKER, old_shift)
    night.transfers["A"] = AccessGrant("A", LOCKER, new_shift.shift_id)
    result = night.run(ScopedNightPolicy(), AccessAction.SETTLE, new_shift, moment=20)

    assert result.grants_transferred[0].shift_id == "night-2"
    assert result.attempts[0].allowed is True
    assert result.attempts[0].action is AccessAction.SETTLE
