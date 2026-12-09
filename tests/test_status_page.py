"""The status page counts rows of the copied files and must never show their content."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "status-page.sh"


def pack(path: Path, text: str) -> None:
    subprocess.run(["zstd", "-q", "-o", str(path)], input=text, text=True, check=True)


@pytest.mark.skipif(shutil.which("zstd") is None, reason="needs zstd")
def test_counts_complete_days_only_and_shows_no_content(tmp_path: Path) -> None:
    data, web = tmp_path / "data", tmp_path / "www"
    data.mkdir()
    day = "2026-11-29"
    pack(data / f"spikes-{day}.csv.zst", "time,asset_id,market\n")
    pack(data / f"market_snapshots-{day}.csv.zst", 'time,condition_id,outcome_prices\nt,m1,"{1,2}"\nt,m1,x\nt,m2,x\n')
    pack(data / f"trades-{day}.csv.zst", "time,proxy_wallet\nt,secretwallet\n")
    pack(data / f"price_changes-{day}.csv.zst", "time\n")
    pack(data / "trades-2026-11-30.csv.zst", "time\n")  # day still being copied
    for table in ("spikes", "market_snapshots", "trades", "price_changes"):
        pack(data / f"{table}-2026-12-10.csv.zst", "time,condition_id\n")

    subprocess.run(["bash", str(SCRIPT), str(data), str(web)], check=True)

    page = (web / "index.html").read_text()
    assert f"<tr><td>{day}</td><td>0</td><td>2</td><td>1</td>" in page
    assert "2026-11-30" not in page
    assert f'<tr><td>{day}</td>' in page  # before the test period: no marker
    assert '<tr class="test"><td>2026-12-10</td>' in page
    assert "secretwallet" not in page and "m1" not in page
