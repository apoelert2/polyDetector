"""The off-site backup key may run scripts/export.sh only: its argument check is the security boundary."""

import os
import subprocess
from pathlib import Path

import pytest

EXPORT = Path(__file__).parents[1] / "scripts" / "export.sh"


@pytest.mark.parametrize(
    "request_",
    ["", "trades", "pg_authid 2026-12-01", "trades 2026-12-01; id", "trades 2026-12-01\nid", "trades $(id)"],
)
def test_refuses_anything_but_a_known_table_and_a_date(request_: str) -> None:
    env = {**os.environ, "SSH_ORIGINAL_COMMAND": request_}
    result = subprocess.run(["bash", str(EXPORT)], env=env, capture_output=True, text=True)
    assert (result.returncode, result.stdout) == (2, "")
