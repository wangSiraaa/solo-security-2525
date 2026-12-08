"""Locker-passage evidence and after-sales decisions (过柜证据 / 售后台).

This module sits next to the confidential diagnostic channel rather than inside
it.  The channel proves which public process receipt arrived; these types answer
a different, narrower question:

* may after-sales issue a settlement voucher asserting that a parcel **never
  legally passed a locker** during the period in which it could have done so;
* or must the case stay in review / preservation because a sealing window is
  still open, a receipt is still owed, or a legal passage is already proven?

A missing report and a proven legal passage are deliberately not interchangeable:

* an incomplete window can only produce a *pending proof* request, never a
  negative conclusion;
* a legally proven passage remains a positive fact even when another report is
  late, and therefore blocks promising the same locker capacity to a new customer.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Tuple


class WindowState(str, Enum):
    """Integrity state of one sealed business window (封口窗口)."""

    SEALED_COMPLETE = "sealed_complete"
    SEALED_INCOMPLETE = "sealed_incomplete"
    OPEN = "open"


class PassageProposition(str, Enum):
    """What a passage fact claims, independent of whether its proof is complete."""

    PASSED = "passed"
    NOT_OBSERVED = "not_observed"


class ProofState(str, Enum):
    """Whether a passage proposition currently has complete legal proof."""

    PROVEN = "proven"
    PENDING = "pending"


class Disposition(str, Enum):
    """After-sales work-list result."""

    CLOSE = "close"
    REVIEW_PENDING = "review_pending"
    PRESERVE_HOLD = "preserve_hold"


class VoucherKind(str, Enum):
    """Vouchers the after-sales desk is allowed to issue."""

    NEVER_PASSED_SETTLEMENT = "never_passed_settlement"
    PRESERVATION_NOTE = "preservation_note"
    REVIEW_HOLD = "review_hold"


@dataclass(frozen=True)
class TimeWindow:
    """A half-open interval ``[start, end)``; ``end=None`` means still open."""

    start: int
    end: Optional[int] = None

    def covers(self, moment: int) -> bool:
        return self.start <= moment and (self.end is None or moment < self.end)

    @property
    def is_open(self) -> bool:
        return self.end is None


@dataclass(frozen=True)
class LockerPassageFact:
    """A diagnostic-side fact with an integrity scope and a proof request.

    ``proposition`` describes what the station observed.  ``proof_state``
    describes whether the receipts needed to make that observation legally
    usable are already complete.  A pending positive fact is therefore distinct
    from both a proven positive passage and a proven negative window.
    """

    receipt_id: str
    station_id: str
    locker_point: str
    scope: TimeWindow
    proposition: PassageProposition
    proof_state: ProofState
    pending_reason: str = ""
    required_receipt: Optional[str] = None

    @property
    def is_legal_passage(self) -> bool:
        return (
            self.proposition is PassageProposition.PASSED
            and self.proof_state is ProofState.PROVEN
        )


@dataclass(frozen=True)
class SealedWindow:
    """A shift window and the passage facts available inside its scope."""

    window_id: str
    station_id: str
    scope: TimeWindow
    state: WindowState
    facts: Tuple[LockerPassageFact, ...] = ()
    missing_receipts: Tuple[str, ...] = ()

    @property
    def allows_negative_conclusion(self) -> bool:
        """A complete, sealed, passage-free window may prove absence."""

        if self.state is not WindowState.SEALED_COMPLETE:
            return False
        return not any(fact.proposition is PassageProposition.PASSED for fact in self.facts)

    @property
    def legal_passages(self) -> Tuple[LockerPassageFact, ...]:
        return tuple(fact for fact in self.facts if fact.is_legal_passage)

    @property
    def pending_passages(self) -> Tuple[LockerPassageFact, ...]:
        return tuple(
            fact
            for fact in self.facts
            if fact.proposition is PassageProposition.PASSED
            and fact.proof_state is ProofState.PENDING
        )


@dataclass(frozen=True)
class NegativeVerdict:
    """A complete evidence package proving there was no legal locker passage."""

    receipt_id: str
    station_id: str
    eligible_scope: TimeWindow
    sealed_window_ids: Tuple[str, ...]
    reason: str = "complete sealed windows cover the eligible scope and no passage is recorded"


@dataclass(frozen=True)
class LockerEvidencePackage:
    """Complete evidence needed to decide whether a return locker can settle."""

    receipt_id: str
    station_id: str
    eligible_scope: TimeWindow
    windows: Tuple[SealedWindow, ...]

    @property
    def legal_passages(self) -> Tuple[LockerPassageFact, ...]:
        return tuple(
            fact
            for window in self.windows
            for fact in window.legal_passages
        )

    @property
    def negative_windows(self) -> Tuple[SealedWindow, ...]:
        """Windows that individually support a negative conclusion."""

        return tuple(window for window in self.windows if window.allows_negative_conclusion)

    @property
    def incomplete_windows(self) -> Tuple[SealedWindow, ...]:
        """Windows that cannot yet support either a positive or negative verdict."""

        return tuple(
            window
            for window in self.windows
            if window.state is not WindowState.SEALED_COMPLETE
        )

    @property
    def missing_receipts(self) -> Tuple[str, ...]:
        pending = {
            fact.required_receipt
            for window in self.windows
            for fact in window.facts
            if fact.proof_state is ProofState.PENDING and fact.required_receipt
        }
        pending.update(
            receipt
            for window in self.windows
            for receipt in window.missing_receipts
        )
        return tuple(sorted(pending))

    @property
    def pending_positive_facts(self) -> Tuple[LockerPassageFact, ...]:
        return tuple(
            fact
            for window in self.windows
            for fact in window.pending_passages
        )

    def negative_verdict(self) -> Optional[NegativeVerdict]:
        """Return an absence verdict only when the whole eligible scope is closed.

        The evidence must have no proven legal passage, every relevant window must
        be sealed and complete, and the sealed windows must contiguously cover the
        entire eligible scope.  An open window, a gap, or a missing return receipt
        leaves the answer as pending proof rather than absence.
        """

        if self.legal_passages or self.incomplete_windows:
            return None
        if not self.windows or not self._covers_eligible_scope():
            return None
        return NegativeVerdict(
            receipt_id=self.receipt_id,
            station_id=self.station_id,
            eligible_scope=self.eligible_scope,
            sealed_window_ids=tuple(window.window_id for window in self.negative_windows),
        )

    def _covers_eligible_scope(self) -> bool:
        windows = sorted(self.windows, key=lambda window: window.scope.start)
        cursor = self.eligible_scope.start
        for window in windows:
            if window.scope.start != cursor or window.scope.is_open:
                return False
            assert window.scope.end is not None
            if window.scope.end < cursor:
                return False
            cursor = window.scope.end
        return cursor == self.eligible_scope.end


@dataclass(frozen=True)
class AfterSalesCase:
    """Facts known only to the after-sales desk (售后台另知的事实)."""

    receipt_id: str
    customer_promised_tonight: bool
    site_has_custody: bool
    item_is_returnable: bool
    currently_held: bool = False


@dataclass(frozen=True)
class AfterSalesDecision:
    """A concrete work-list action and the voucher that supports it."""

    receipt_id: str
    disposition: Disposition
    voucher_kind: VoucherKind
    reason: str
    negative_verdict: Optional[NegativeVerdict] = None
    missing_receipts: Tuple[str, ...] = ()
    blocked_window_ids: Tuple[str, ...] = ()
    legal_passage: Optional[LockerPassageFact] = None
    retain_reservation: bool = False

    @property
    def can_repromise_locker_to_new_customer(self) -> bool:
        """Only a closed never-passed case releases the physical locker capacity."""

        return (
            self.disposition is Disposition.CLOSE
            and self.voucher_kind is VoucherKind.NEVER_PASSED_SETTLEMENT
            and self.legal_passage is None
        )


class AfterSalesDesk:
    """Applies business facts on top of a diagnostic evidence package."""

    def decide(
        self,
        evidence: LockerEvidencePackage,
        case: AfterSalesCase,
    ) -> AfterSalesDecision:
        if case.receipt_id != evidence.receipt_id:
            raise ValueError("evidence package and after-sales case refer to different receipts")

        legal = evidence.legal_passages[0] if evidence.legal_passages else None
        if legal is not None:
            # A proven positive fact cannot be rewritten as absence.  The item and
            # locker state must be preserved until the physical chain is resolved.
            return AfterSalesDecision(
                receipt_id=case.receipt_id,
                disposition=Disposition.PRESERVE_HOLD,
                voucher_kind=VoucherKind.PRESERVATION_NOTE,
                reason=f"legal passage at {legal.locker_point} is proven; do not repromise the locker",
                legal_passage=legal,
                retain_reservation=True,
            )

        verdict = evidence.negative_verdict()
        if verdict is not None:
            if case.item_is_returnable:
                # No-passage proof closes the entrustment only when the parcel can
                # actually be returned or otherwise accounted for by after-sales.
                return AfterSalesDecision(
                    receipt_id=case.receipt_id,
                    disposition=Disposition.CLOSE,
                    voucher_kind=VoucherKind.NEVER_PASSED_SETTLEMENT,
                    reason="complete evidence proves no locker passage and the item is returnable",
                    negative_verdict=verdict,
                )
            return AfterSalesDecision(
                receipt_id=case.receipt_id,
                disposition=Disposition.PRESERVE_HOLD,
                voucher_kind=VoucherKind.PRESERVATION_NOTE,
                reason="no-passage evidence is complete, but the item is not presently returnable",
                negative_verdict=verdict,
                retain_reservation=case.currently_held,
            )

        blocked = tuple(window.window_id for window in evidence.incomplete_windows)
        if evidence.pending_positive_facts:
            reason = "a passage event is awaiting its precursor receipt; absence cannot be signed"
        elif not case.site_has_custody:
            reason = "site custody is unproven while the sealing scope is incomplete"
        else:
            reason = "eligible sealing scope is incomplete; missing evidence is not proof of absence"

        if not case.site_has_custody:
            # After-sales cannot close or safely release what it cannot prove it
            # holds; preserve the current physical/customer commitment.
            disposition = Disposition.PRESERVE_HOLD
            voucher_kind = VoucherKind.PRESERVATION_NOTE
        else:
            disposition = Disposition.REVIEW_PENDING
            voucher_kind = VoucherKind.REVIEW_HOLD
        return AfterSalesDecision(
            receipt_id=case.receipt_id,
            disposition=disposition,
            voucher_kind=voucher_kind,
            reason=reason,
            missing_receipts=evidence.missing_receipts,
            blocked_window_ids=blocked,
            retain_reservation=case.customer_promised_tonight or case.currently_held,
        )

    def issue_never_passed_voucher(
        self,
        evidence: LockerEvidencePackage,
        case: AfterSalesCase,
    ) -> AfterSalesDecision:
        """Issue the requested voucher or refuse with a review/preservation result."""

        decision = self.decide(evidence, case)
        if decision.voucher_kind is not VoucherKind.NEVER_PASSED_SETTLEMENT:
            raise ValueError(
                f"cannot sign never-passed settlement for {case.receipt_id}: {decision.reason}"
            )
        return decision
