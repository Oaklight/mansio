import os
import time
from pathlib import Path

from research.background_swarm.handlers import HandlerOutcome


def factory(agent_id, collector_id, peers, mode):
    def handler(request):
        if not os.environ.get("SWARM_TEST_FAST"):
            Path(os.environ["SWARM_TEST_READY"]).write_text("ready", encoding="utf-8")
            time.sleep(30)
        return HandlerOutcome(
            report_text="recovered-after-sigkill",
            artifact=b'{"value": 1, "recovered": true}',
            outcome="completed",
        )

    return handler
