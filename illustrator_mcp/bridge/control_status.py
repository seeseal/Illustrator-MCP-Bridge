"""Non-evaluating panel inspection. Status is never completion evidence."""
import asyncio
from copy import deepcopy
import time
from uuid import uuid4

CAPABILITY = "panel_control_status_v1"
REQUEST = "control_status_request"
RESPONSE = "control_status_response"
DEADLINE = 5.0
MANUAL_RECOVERY = "docs/P0_HOST_LIFETIME.md#manual-recovery-when-callbacks-are-lost"


class PanelControlStatus:
    """Owned by the bridge loop; coalesces inspection without host admission."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.supported = False
        self._task = None
        self._pending = None
        self._token = None
        self._snapshot = None
        self._observed = None
        self._connection_epoch = 0

    def unavailable(self, reason):
        return {"status": "unavailable", "reason": reason, "fresh": False,
                "snapshot": deepcopy(self._snapshot),
                "snapshotAgeMs": (round((time.monotonic() - self._observed) * 1000)
                                  if self._observed is not None else None),
                "automaticRecovery": "unsupported_unqualified",
                "manualRecovery": MANUAL_RECOVERY}

    def disconnect(self):
        self._connection_epoch += 1
        self.supported = False
        if self._pending is not None and not self._pending.done():
            self._pending.set_result(None)

    def receive(self, data):
        if (data.get("controlToken") != self._token or self._pending is None
                or self._pending.done()):
            return
        snapshot = data.get("snapshot")
        if (not isinstance(snapshot, dict) or snapshot.get("version") != 1
                or not isinstance(snapshot.get("panelSession"), str)
                or not isinstance(snapshot.get("requests"), list)
                or len(snapshot["requests"]) > 128):
            return
        self._snapshot = deepcopy(snapshot)
        self._observed = time.monotonic()
        self._pending.set_result(deepcopy(snapshot))

    async def inspect(self):
        if not self.bridge.is_connected():
            return self.unavailable("disconnected")
        if not self.supported:
            return self.unavailable("unsupported_peer")
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._request())
        # Cancelling one inspector must not cancel another inspector's request.
        return deepcopy(await asyncio.shield(self._task))

    async def _exchange(self, token, pending):
        import json
        await self.bridge.server.send(json.dumps({"type": REQUEST, "controlToken": token}))
        return await pending

    async def _request(self):
        epoch = self._connection_epoch
        self._token = uuid4().hex
        self._pending = asyncio.get_running_loop().create_future()
        try:
            # asyncio.wait_for, not asyncio.timeout (Python 3.11+): on 3.10 the AttributeError fell
            # into the blanket except below and every inspection read "control_transport_unavailable".
            snapshot = await asyncio.wait_for(self._exchange(self._token, self._pending), DEADLINE)
            if snapshot is None or epoch != self._connection_epoch:
                return self.unavailable("disconnected")
            return {"status": "available", "fresh": True, "snapshot": snapshot,
                    "snapshotAgeMs": 0, "automaticRecovery": "unsupported_unqualified",
                    "manualRecovery": MANUAL_RECOVERY}
        except asyncio.TimeoutError:  # the built-in TimeoutError only from Python 3.11
            return self.unavailable("control_timeout")
        except Exception:
            return self.unavailable("control_transport_unavailable")
        finally:
            self._pending = None
            self._token = None


async def inspect_panel(bridge):
    """Bound the caller's wait even when the bridge event loop cannot respond."""
    if bridge is None:
        return PanelControlStatus(None).unavailable("disconnected")
    control = getattr(bridge, "control_status", None)
    if not isinstance(control, PanelControlStatus):
        return PanelControlStatus(None).unavailable("unsupported_peer")
    loop = bridge.loop
    if loop is None or not loop.is_running():
        return control.unavailable("control_transport_unavailable")
    if loop is asyncio.get_running_loop():
        return await control.inspect()
    inspection = control.inspect()
    try:
        future = asyncio.run_coroutine_threadsafe(inspection, loop)
    except RuntimeError:
        inspection.close()
        return control.unavailable("control_transport_unavailable")
    try:
        return await asyncio.wait_for(asyncio.wrap_future(future), DEADLINE)
    except asyncio.TimeoutError:  # the built-in TimeoutError only from Python 3.11
        return control.unavailable("control_timeout")
    except Exception:
        return control.unavailable("control_transport_unavailable")
