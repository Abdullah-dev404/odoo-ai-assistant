import re
from pathlib import Path


def test_no_setting_shares_its_line_with_a_comment() -> None:
    """Docker Compose reads the comment after an empty value as the value itself."""
    lines = (Path(__file__).parents[3] / ".env.example").read_text().splitlines()
    settings = [line for line in lines if line and not line.startswith("#")]
    assert len(settings) > 20
    assert [line for line in settings if not re.fullmatch(r"[A-Z_]+=\S*", line)] == []
