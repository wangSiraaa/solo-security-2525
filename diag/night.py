"""Shift custody, locker permissions, and one-shot night retransmission.

The return locker distinguishes *receipt restoration* (recovering the legal
process receipt) from *custody/access transfer* (moving locker-door authority to
a different duty shift).  Restoring a missing precursor can make a failure
locatable without granting the new shift access to the physical locker.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Optional, Tuple

from .locker import (
    LockerEvidencePackage,
    LockerPassageFact,
    SealedWindow,
    TimeWindow,
    WindowState,
)


class AccessAction(str, Enum):
    PICKUP = "pickup"
    SETTLE = "settle"


@dataclass(frozen=True)
class Shift:
    """A duty shift that may hold locker-door authority."""

    shift_id: str
    station_id: str
    start: int
    end: Optional[int] = None

    @property
    def is_closed(self) -> bool:
        return self.end is not None

    def active_at(self, moment: int) -> bool:
        return self.start <= moment and (self.end is None or moment < self.end)


@dataclass(frozen=True)
class SignedStep:
    """One step signed off during a normal shift."""

    name: str
    receipt_id: str
    present: bool = True


@dataclass(frozen=True)
class ShiftSignOff:
    """The registered process checklist signed at shift close.

    A sealed window is complete only when every registered step has a legal
    receipt.  An absent step becomes an outstanding receipt; it does not create a
    negative locker conclusion by itself.
    """

    window_id: str
    shift: Shift
    required_steps: Tuple[str, ...]
    signed_steps: Tuple[SignedStep, ...]

    def missing_steps(self) -> Tuple[str, ...]:
        present = {step.name for step in self.signed_steps if step.present}
        return tuple(name for name in self.required_steps if name not in present)

    def seal(self, facts: Tuple[LockerPassageFact, ...]) -> SealedWindow:
        if self.shift.end is None:
            raise ValueError("cannot seal a window while the shift is still open")
        missing = self.missing_steps()
        state = WindowState.SEALED_COMPLETE if not missing else WindowState.SEALED_INCOMPLETE
        return SealedWindow(
            window_id=self.window_id,
            station_id=self.shift.station_id,
            scope=TimeWindow(self.shift.start, self.shift.end),
            state=state,
            facts=facts,
            missing_receipts=missing,
        )


@dataclass(frozen=True)
class AccessGrant:
    receipt_id: str
    locker_point: str
    shift_id: str


@dataclass(frozen=True)
class AccessAttempt:
    receipt_id: str
    locker_point: str
    shift_id: str
    action: AccessAction
    allowed: bool
    reason: str


@dataclass(frozen=True)
class RestoredReceipt:
    """A public receipt carried by the single supplementary transmission.

    ``station_id`` is the station whose voucher/process owns the receipt;
    ``source_station_id`` records where the uploaded material came from.  A
    locally complete package can therefore contain a receipt whose remote source
    is still tracked separately by the voucher-chasing policy.
    """

    receipt_id: str
    station_id: str
    required_receipt: str
    source_station_id: Optional[str] = None
    fact: Optional[LockerPassageFact] = None

    @property
    def is_remote_material(self) -> bool:
        return self.source_station_id is not None and self.source_station_id != self.station_id


@dataclass(frozen=True)
class RetransmissionResult:
    """What one night upload changed, without assuming a physical custody move."""

    restored_receipts: Tuple[RestoredReceipt, ...]
    skipped_station_materials: Tuple[RestoredReceipt, ...]
    evidence_by_receipt: Dict[str, LockerEvidencePackage]
    grants_transferred: Tuple[AccessGrant, ...]
    attempts: Tuple[AccessAttempt, ...]


class LockerAccessControl:
    """Grants and checks door authority independently of receipt restoration."""

    def __init__(self) -> None:
        self._grants: Dict[Tuple[str, str], AccessGrant] = {}
        self.attempts: List[AccessAttempt] = []

    def grant(
        self,
        receipt_id: str,
        locker_point: str,
        shift: Shift,
        replace: bool = False,
    ) -> AccessGrant:
        key = (receipt_id, locker_point)
        existing = self._grants.get(key)
        if existing is not None and not replace:
            raise ValueError(f"{receipt_id} already grants {locker_point} to {existing.shift_id}")
        if existing is None and replace:
            raise ValueError(f"cannot replace missing locker authority for {receipt_id} at {locker_point}")
        if shift.is_closed:
            raise ValueError(f"shift {shift.shift_id} is closed and cannot hold locker authority")
        grant = AccessGrant(receipt_id, locker_point, shift.shift_id)
        self._grants[key] = grant
        return grant

    def transfer(self, receipt_id: str, locker_point: str, target: Shift) -> AccessGrant:
        """Move only locker-door authority; it does not create or restore a receipt."""

        if (receipt_id, locker_point) not in self._grants:
            raise KeyError(f"no existing locker authority for {receipt_id} at {locker_point}")
        return self.grant(receipt_id, locker_point, target, replace=True)

    def authority_for(self, receipt_id: str, locker_point: str) -> Optional[AccessGrant]:
        return self._grants.get((receipt_id, locker_point))

    def can_act(
        self,
        receipt_id: str,
        locker_point: str,
        shift: Shift,
        action: AccessAction,
        moment: int,
    ) -> AccessAttempt:
        grant = self._grants.get((receipt_id, locker_point))
        allowed = (
            grant is not None
            and grant.shift_id == shift.shift_id
            and shift.active_at(moment)
            and not shift.is_closed
        )
        if grant is None:
            reason = "no locker authority registered"
        elif grant.shift_id != shift.shift_id:
            reason = f"authority belongs to shift {grant.shift_id}, not {shift.shift_id}"
        elif not shift.active_at(moment):
            reason = f"shift {shift.shift_id} is not active at {moment}"
        else:
            reason = f"shift {shift.shift_id} may {action.value}"
        attempt = AccessAttempt(receipt_id, locker_point, shift.shift_id, action, allowed, reason)
        self.attempts.append(attempt)
        return attempt


class ScopedNightPolicy:
    """Use every locally complete item in the one upload; retain B's reservation.

    This is the "look at the scope this station has verified as complete" policy.
    A locally complete package can settle A tonight even though B's off-station
    scan is still in transit.  B remains review-pending and its reservation is
    retained.
    """

    name = "scoped_local_complete"

    def should_fetch_remote_material(self, item: RestoredReceipt, evidence: Optional[LockerEvidencePackage]) -> bool:
        return False

    def should_process(self, item: RestoredReceipt, evidence: Optional[LockerEvidencePackage]) -> bool:
        return evidence is not None and not evidence.incomplete_windows and not evidence.pending_positive_facts


class VoucherChasingPolicy:
    """Fetch the corresponding station material before processing a voucher.

    The same physical upload is not treated as enough by itself: any receipt whose
    voucher names another station waits until that station's material is available
    for a voucher recheck.  This deliberately delays A relative to the scoped
    policy when remote material is still in transit.
    """

    name = "voucher_specific_station_chase"

    def should_fetch_remote_material(self, item: RestoredReceipt, evidence: Optional[LockerEvidencePackage]) -> bool:
        if item.is_remote_material:
            return True
        return evidence is None or bool(evidence.missing_receipts)

    def should_process(self, item: RestoredReceipt, evidence: Optional[LockerEvidencePackage]) -> bool:
        if self.should_fetch_remote_material(item, evidence):
            return False
        return evidence is not None and not evidence.incomplete_windows and not evidence.pending_positive_facts


@dataclass
class NightRetransmission:
    """A single supplementary upload with immutable contents for the night."""

    batch_id: str
    items: Tuple[RestoredReceipt, ...]
    evidence_builder: Callable[[RestoredReceipt], Optional[LockerEvidencePackage]]
    access: LockerAccessControl = field(default_factory=LockerAccessControl)
    transfers: Dict[str, AccessGrant] = field(default_factory=dict)
    processed_ids: List[str] = field(default_factory=list)

    def run(
        self,
        policy: "ScopedNightPolicy | VoucherChasingPolicy",
        entrance: AccessAction,
        acting_shift: Shift,
        moment: int,
    ) -> RetransmissionResult:
        restored: List[RestoredReceipt] = []
        skipped: List[RestoredReceipt] = []
        packages: Dict[str, LockerEvidencePackage] = {}
        grants: List[AccessGrant] = []
        attempts: List[AccessAttempt] = []

        for item in self.items:
            # One upload means one ingestion moment; policy may only choose whether
            # to use available evidence now or hold it for a station recheck.
            restored.append(item)
            evidence = self.evidence_builder(item)
            if evidence is not None:
                packages[item.receipt_id] = evidence

            if policy.should_fetch_remote_material(item, evidence):
                skipped.append(item)
                continue
            if not policy.should_process(item, evidence):
                skipped.append(item)
                continue
            assert evidence is not None  # should_process rejects unavailable packages

            self.processed_ids.append(item.receipt_id)
            transfer = self.transfers.get(item.receipt_id)
            if transfer is not None:
                # A receipt restoration and a custody transfer are separate facts.
                grants.append(self.access.grant(
                    transfer.receipt_id,
                    transfer.locker_point,
                    acting_shift,
                    replace=True,
                ))
                locker_point = transfer.locker_point
            else:
                locker_point = self._locker_point(evidence)
            attempts.append(self.access.can_act(
                item.receipt_id,
                locker_point,
                acting_shift,
                entrance,
                moment,
            ))

        return RetransmissionResult(
            restored_receipts=tuple(restored),
            skipped_station_materials=tuple(skipped),
            evidence_by_receipt=packages,
            grants_transferred=tuple(grants),
            attempts=tuple(attempts),
        )

    @staticmethod
    def _locker_point(evidence: LockerEvidencePackage) -> str:
        for window in evidence.windows:
            for fact in window.facts:
                return fact.locker_point
        return "unregistered-locker"
