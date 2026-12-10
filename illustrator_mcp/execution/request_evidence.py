"""Immutable, request-bound terminal callback evidence; never outcome evidence."""
from dataclasses import dataclass, replace, asdict

CAPABILITY = "execution_evidence_v1"


@dataclass(frozen=True)
class RequestEvidence:
    job_id: str
    request_id: int
    request_token: str
    generation: int
    panel_session: str
    kind: str | None = None
    outstanding: tuple[tuple[int, str], ...] = ()

    @property
    def ended(self):
        return self.kind in ("callback", "refused") and not self.outstanding

    def snapshot(self):
        return asdict(self)

    def accept(self, frame):
        if (type(frame.get("id")) is not int or frame.get("id") != self.request_id or frame.get("jobId") != self.job_id
                or frame.get("requestToken") != self.request_token
                or type(frame.get("connectionGeneration")) is not int
                or frame["connectionGeneration"] != self.generation):
            return None
        value = frame.get("evaluationEvidence")
        if (not isinstance(value, dict) or type(value.get("version")) is not int
                or value["version"] != 1 or value.get("panelSession") != self.panel_session):
            return None
        kind = value.get("kind")
        if kind not in ("callback", "refused"):
            return None
        if value.get("originalCallback") is not (kind == "callback"):
            return None
        calls = value.get("outstandingTransport")
        if not isinstance(calls, list) or len(calls) > 128:
            return None
        outstanding = []
        for call in calls:
            if (not isinstance(call, dict) or type(call.get("evaluationId")) is not int
                    or call["evaluationId"] < 1 or call.get("phase") not in ("payload_read", "payload_release")):
                return None
            outstanding.append((call["evaluationId"], call["phase"]))
        if len({item[0] for item in outstanding}) != len(outstanding) or (kind == "refused" and outstanding):
            return None
        # Terminal delivery cannot start more evaluations. Replays only refine
        # missing callbacks, never resurrect an obligation already discharged.
        if self.kind is not None and (kind != self.kind or not set(outstanding).issubset(self.outstanding)):
            return None
        return replace(self, kind=kind, outstanding=tuple(outstanding))
