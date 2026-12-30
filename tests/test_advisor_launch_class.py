"""ADR 0005 §12, the advisor launch class, kept checkable (#661).

The outer sandbox is removed (#682), and with it the code D5.1, D7.1 and D8.2
described. The advisor class §12 specifies was never built on it: EPIC #660
still reads the section as the contract of a future launch, so its tables stay
complete against D5.1's resources, the credential modes of D7.1 and the
default environment allow-list. These tests read the record only.
"""

from __future__ import annotations

import re
from pathlib import Path

from autoforge.child_env import override_names
from autoforge.config import DEFAULT_ENV_ALLOWLIST, ENV_ALLOWLIST_REACH
from autoforge.executor import select_environment

# D7.1's credential modes and D8.2's CA bundle names, as the removed policy
# compiler named them (``git show 74ef889d:src/autoforge/sandbox_policy.py``).
AUTH_MODES = {"none", "env", "file-ro", "dir-rw", "keyring"}
CA_BUNDLE_NAMES = (
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
)


def _resource_rows(section: str, header: str) -> list[list[str]]:
    """The body rows of the first table in ``section`` whose header row
    starts with ``| <header>`` (indented or not), each as its stripped cells."""
    lines = [line.strip() for line in section.splitlines()]
    at = next(i for i, line in enumerate(lines) if line.startswith(f"| {header}"))
    rows = []
    for line in lines[at + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows


def test_adr_0005_advisor_column_takes_every_resource_row():
    """ADR 0005 §12 (#661) maps the advisor launch class row by row: its
    table has exactly D5.1's resources, in D5.1's order, so a resource added
    to the table later has no advisor mapping until someone decides one. The
    class keeps no git surface, no controller state and no persistent cache.
    The class is specified only: no launch of it exists."""
    adr = Path(__file__).resolve().parents[1] / "docs" / "adr"
    text = (adr / "0005-outer-sandbox-and-host-resource-capability-model.md").read_text()
    d5 = text[text.index("\n**D5.1 (#168).**") : text.index("\n### 2.6 ")]
    s12 = text[text.index("\n## 12. Amendment: the advisor launch class") :]
    resources = [row[0] for row in _resource_rows(d5, "Resource | REMOTE agent |")]
    advisor = dict((row[0], row[1]) for row in _resource_rows(s12, "Resource | advisor |"))
    assert resources and list(advisor) == resources
    for row in (
        "the workspace's `.git` entry",
        "git objects",
        "git common dir (`config`, `hooks`, `refs`, `packed-refs`, `info`, "
        "and every entry not masked)",
        "the REMOTE controller checkout, `.autoforge/` state and run logs",
        "GitHub and git credentials",
    ):
        assert advisor[row].startswith("absent"), row
    assert "none persistent" in advisor["build and tool cache (`XDG_CACHE_HOME`)"]
    assert "evidence bundle, read-only" in advisor["per-launch read context (ADR 0004 D10.2)"]
    assert advisor["provider configuration"].startswith("absent")
    assert advisor["provider model auth"].startswith("one environment variable")


def _advisor_section() -> str:
    """ADR 0005 §12, the advisor launch class (#661)."""
    adr = Path(__file__).resolve().parents[1] / "docs" / "adr"
    text = (adr / "0005-outer-sandbox-and-host-resource-capability-model.md").read_text()
    return text[text.index("\n## 12. Amendment: the advisor launch class") :]


def _advisor_environment(s12: str) -> tuple[dict[str, str], list[str]]:
    """§12 D8.2's grants: each literal name to where its value comes from,
    and the rows that name no literal (a name the configuration or the
    provider's advisor declaration gives)."""
    source: dict[str, str] = {}
    unnamed = []
    for cell, origin, _ in _resource_rows(s12, "Names | Value from | advisor |"):
        literals = re.findall(r"`([^`]*)`", cell)
        if not literals:
            unnamed.append(cell)
            continue
        # A row of literals holds nothing else: no "...", no prose that widens it.
        assert re.sub(r"`[^`]*`", "", cell).strip(" ,") == "", cell
        for name in literals:
            assert name not in source, name
            source[name] = origin
    return source, unnamed


def test_adr_0005_advisor_gets_one_env_credential_and_a_closed_environment():
    """ADR 0005 §12 D7.1 and D8.2 (#661, PR #676 R1-F1): of the credential
    modes a provider can declare, an advisor is granted ``env`` alone, so it
    reads no provider directory and leaves nothing in one. Every entry
    another launch inherits by is decided on its own, as replaced, checked
    or refused, and none of the ``execution`` allow-lists, which can carry an
    unrelated credential, is read. A mode, a default entry or an allow-list
    key added later has no answer here until someone decides one."""
    s12 = _advisor_section()
    modes = {row[0].strip("`"): row[1] for row in _resource_rows(s12, "Mode | advisor |")}
    assert set(modes) == AUTH_MODES
    assert [mode for mode, answer in modes.items() if answer.startswith("granted")] == ["env"]
    for mode in ("file-ro", "dir-rw", "keyring"):
        assert modes[mode].startswith("refused"), mode

    source, _ = _advisor_environment(s12)
    entries: dict[str, str] = {}
    for cell, answer in _resource_rows(s12, "Inherited entry | advisor |"):
        entries |= dict.fromkeys(re.findall(r"`([^`]+)`", cell), answer.split(":")[0])
    assert sorted(set(DEFAULT_ENV_ALLOWLIST) - set(entries)) == []
    granted_as = {"replaced": "controller", "checked": "operator, checked"}
    for entry, answer in entries.items():
        assert answer in ("replaced", "checked", "refused"), entry
        # The two tables agree: a refused entry is no grant, and the others
        # are grants whose value comes from where the answer says.
        assert source.get(entry) == granted_as.get(answer), entry
        if entry.endswith("*"):
            assert answer == "refused", entry
    for key in ENV_ALLOWLIST_REACH:
        assert entries[f"execution.{key}"] == "refused", key


def test_adr_0005_advisor_environment_admits_exact_names_only():
    """ADR 0005 §12 D8.2 (#661, PR #676 R2-F1): the advisor's environment is
    a list of exact names, whatever the default agent list holds. A trailing
    star is a prefix to ``select_environment``, so one here would admit any
    host variable that begins like an approved one. The operator's own values
    are read for a few named variables only, and the rest the controller sets."""
    s12 = _advisor_section()
    source, unnamed = _advisor_environment(s12)
    for name in source:
        assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name), name
    assert set(source.values()) == {"controller", "operator, checked"}
    assert {name for name, origin in source.items() if origin == "operator, checked"} == {
        "SHELL",
        *CA_BUNDLE_NAMES,
        *("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"),
    }
    assert [name for name in source if name.startswith("LC_")] == ["LC_ALL"]
    assert set(override_names()) <= set(source)
    # The two grants with no literal name are each given by an exact name.
    assert len(unnamed) == 2 and all("by its exact name" in cell for cell in unnamed)

    # A host that holds an unrelated variable beside every approved name and
    # under every prefix the default list has: none of them is selected.
    prefixes = [entry[:-1] for entry in DEFAULT_ENV_ALLOWLIST if entry.endswith("*")]
    assert "LC_" in prefixes
    unrelated = {f"{stem}_PRIVATE_DATA": "x" for stem in (*source, "LC", "ANTHROPIC")}
    unrelated |= {f"{prefix}PRIVATE_DATA": "x" for prefix in prefixes}
    host = dict.fromkeys(source, "approved") | unrelated
    assert select_environment(DEFAULT_ENV_ALLOWLIST, host).keys() & unrelated.keys()
    assert set(select_environment(source, host)) == set(source)
