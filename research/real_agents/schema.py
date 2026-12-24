"""Event key names used by this track. Single place to change when the Stage D (agent_d) schema is finalised.
Keys marked NEW are additive and owned by this track; the rest mirror agent_d as of scale-eval's 2026-12-23 draft and are
UNSTABLE until a reviewed Stage D SHA is announced."""

EV = "ev"
AGENT = "agent"
T = "t"
TASK = "task"
FENCE = "fence"
# event names (mirror agent_d)
CLAIM, CALL, TOOL, VERDICT, ACK, RELEASE = "claim", "call", "tool", "verdict", "ack", "release"
AGENT_START, AGENT_EXIT = "agent_start", "agent_exit"
# call fields (mirror agent_d)
T0, T1, STATUS = "t0", "t1", "status"
# NEW additive keys
GATE_WAIT_S = "gate_wait_s"
TURN = "turn"
IDENTITY_ARM = "identity_arm"
SHARD = "shard"
NEW_KEYS = (GATE_WAIT_S, TURN, IDENTITY_ARM, SHARD)
