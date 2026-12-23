"""Integration probes whose observed values are also checked by make verify."""
import json
import os
from pathlib import Path


def record(name, **observations):
    folder = os.environ.get("FOUNDRY_TEST_EVIDENCE")
    if folder:
        with (Path(folder) / f"{name}.json").open("x") as f:
            json.dump(observations, f)
