"""Small checks for the readers: scrambled PDF formulas, quoted patterns in commands, readers in the internet sandbox."""
from __future__ import annotations

import pytest

from app.modules.memory.pdf_text import scrambled_formulas
from app.modules.workspace_actions import internet_run
from app.modules.workspace_actions.internet_run import _says_something


def test_a_page_with_scattered_exponents_is_flagged_and_plain_text_is_not() -> None:
    scattered = "\n".join(["Nu = 0.023 Re", "0.8", "Pr", "n", "where", "2", "d", "h", "k", "(1 +", "x", "3", "= f"] * 2)
    plain = "\n".join(["The heat transfer coefficient depends on the velocity of the fluid in the tube."] * 12)
    assert scrambled_formulas(scattered) and not scrambled_formulas(plain)


@pytest.mark.parametrize("command", [
    'curl -sL https://example.org/t.pdf -o t.pdf && pdftotext t.pdf - | grep -iE "\\bNu\\b|Re$" | head -20',
    "pdftotext t.pdf - | grep -n 'Nu = $x\\|a'",
    'curl https://example.org/a.pdf -o t.pdf; grep -c "Nusselt" t.txt',
])
def test_quoted_patterns_of_local_commands_are_not_judged_as_a_message(command: str) -> None:
    assert _says_something(command) is False


@pytest.mark.parametrize("command", ['echo $HOME', 'curl "https://x.org/$Q"', "curl -d 'a' https://x.org", "cat <<EOF",
                                     'curl "https://x.org/`id`"', "curl https://x.org/\\x"])
def test_expansion_and_data_to_send_are_still_judged(command: str) -> None:
    assert _says_something(command) is True


def test_the_pdf_reader_is_offered_read_only_to_the_internet_sandbox() -> None:
    names = {folder.name for folder in internet_run._pdf_reader_folders()}
    assert "pypdfium2" in names
