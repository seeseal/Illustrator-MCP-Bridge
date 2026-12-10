// Generated from illustrator_mcp/schemas/transport.json; do not edit.
export const TRANSPORT = {
  "frames": {
    "complete": "complete",
    "progress": "progress",
    "ack": "completion_ack",
    "heartbeat": "heartbeat"
  },
  "fileHandoff": {
    "capability": "file-handoff-v1",
    "version": 1,
    "maxBytes": 134217728
  }
} as const;
