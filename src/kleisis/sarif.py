"""Write findings as a log of the findings profile of Elenchos, a subset of SARIF 2.1.0.

The log holds one run of the driver ``kleisis``, whose driver lists every rule of the catalogue.
Each result names its rule, its level and its message, the file concerned as a physical location
relative to ``SRCROOT``, and one logical location ``<resource>#<locus>``. Kleisis knows no line
or column of a failure, so no result holds a region, and a physical location denotes the whole
file or folder. The gate builds the identity of each result and writes its suppressions; a
producer writes neither.

The run holds one invocation, which states whether the analysis ran to its end. A run that
stopped, at the first failure of the build or on a crash, declares a failed invocation with one
notification of level ``error`` stating why it stopped. The writer of ``elenchos_profile`` builds
the log in the canonical form of the profile.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

import elenchos_profile as profile

from kleisis.findings import RULES, Finding

TOOL_NAME = "kleisis"
LEVEL: Literal["error"] = "error"
"""Every failure of kleisis blocks the command, so every rule and result has level error."""


def resource_path(finding: Finding) -> str:
    """Return the repository-relative POSIX path of the subject; a folder ends with ``/``."""
    if finding.subject is None:
        raise ValueError(f"finding has no subject: {finding.message}")
    path = finding.subject.as_posix()
    if finding.folder:
        return "./" if path == "." else f"{path}/"
    return path


def sarif_log(
    findings: Sequence[Finding], version: str, stopped: str | None = None
) -> dict[str, Any]:
    """Return the log of one run of kleisis of ``version``, with one result per finding.

    ``stopped`` states why the analysis stopped before its end, and is ``None`` for a complete
    run. The analysis of kleisis begins with the command, so ``results`` is always written,
    empty when the run detected nothing before it stopped. The log takes the canonical form of
    the profile, which ``elenchos_profile.log_text`` writes as text.
    """
    tool = profile.Tool(
        name=TOOL_NAME,
        version=version,
        rules=[profile.Rule(rule.id, rule.description, LEVEL) for rule in RULES],
    )
    outcome: profile.Complete | profile.Incomplete = (
        profile.Complete() if stopped is None else profile.Incomplete([stopped], begun=True)
    )
    results = [
        profile.Finding(
            rule_id=finding.rule.id,
            message=finding.message,
            resource=f"path:{resource_path(finding)}",
            locus=finding.locus,
            discriminator=finding.discriminator,
        )
        for finding in findings
    ]
    return profile.build_log(tool, results, outcome)
