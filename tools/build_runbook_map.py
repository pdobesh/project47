"""Build runbook_map.json, alert name -> runbook URL and text (decision X2, brief step 6).

    python tools/build_runbook_map.py                          # check the sample rules, list the alerts
    python tools/build_runbook_map.py --out build/runbook_map.json

It reads every alerting rule (a rule with `alert`) of a Prometheus rule file, by default the
stand-in gateway/alert_rules.sample.yaml, and takes its annotations.runbook_url. The URL must start
with the runbook base URL; the rest names a Markdown file in the runbook folder (default
gateway/runbooks/), whose text goes into the map. The tool function looks an alert up in this map
and nothing else: an exact lookup, no search. tools/package_lambda.py builds the map into the zip.
When Briefs 3 and 4 give real rule files and runbooks, --rules, --runbooks and --base-url point at
them; the code stays.

It stops with exit code 2, and writes nothing, for: a file that is not a rule file, an alerting
rule without runbook_url, an alert name that breaks the alert pattern of proposal schema 2, one alert
with two different URLs, a URL outside the base or naming anything but <name>.md in the folder, and
a runbook file that is missing, empty or not UTF-8.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))  # run as a script: python tools/build_runbook_map.py

from rl_common.schema import ALERT_PATTERN  # noqa: E402

RULES = REPO / "gateway" / "alert_rules.sample.yaml"
RUNBOOKS = REPO / "gateway" / "runbooks"
BASE_URL = "https://github.com/pdobesh/project46/blob/main/gateway/runbooks/"
RUNBOOK_FILE = re.compile(r"[a-z0-9][a-z0-9-]{0,99}\.md")


class MapError(Exception):
    pass


def build(rules: Path = RULES, runbooks: Path = RUNBOOKS, base_url: str = BASE_URL) -> dict[str, dict[str, str]]:
    """alert -> {"url", "text"}, in alert order."""
    try:
        document = yaml.safe_load(Path(rules).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise MapError(f"{rules}: cannot read the rule file ({type(exc).__name__})") from None
    groups = document.get("groups") if isinstance(document, dict) else None
    if not isinstance(groups, list):
        raise MapError(f"{rules}: not a Prometheus rule file (no list `groups`)")
    urls: dict[str, str] = {}
    for group in groups:
        group_rules = group.get("rules") if isinstance(group, dict) else None
        if not isinstance(group_rules, list):
            raise MapError(f"{rules}: a group without a list `rules`")
        for rule in group_rules:
            alert = rule.get("alert") if isinstance(rule, dict) else None
            if alert is None:
                continue  # a recording rule
            if not isinstance(alert, str) or not re.fullmatch(ALERT_PATTERN, alert):
                raise MapError(f"alert name {alert!r} does not match the alert pattern of schema 2")
            url = (rule.get("annotations") or {}).get("runbook_url")
            if not isinstance(url, str) or not url:
                raise MapError(f"{alert}: no annotations.runbook_url")
            if urls.setdefault(alert, url) != url:
                raise MapError(f"{alert}: two different runbook URLs")
    if not urls:
        raise MapError(f"{rules}: no alerting rule")
    return {alert: {"url": url, "text": _runbook_text(alert, url, Path(runbooks), base_url)} for alert, url in sorted(urls.items())}


def _runbook_text(alert: str, url: str, runbooks: Path, base_url: str) -> str:
    name = url[len(base_url) :] if url.startswith(base_url) else None
    if name is None or not RUNBOOK_FILE.fullmatch(name):
        raise MapError(f"{alert}: runbook URL {url} is not <name>.md under {base_url}")
    path = runbooks / name
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise MapError(f"{alert}: cannot read {path.name} ({type(exc).__name__})") from None
    if not text:
        raise MapError(f"{alert}: {path.name} is empty")
    return text


def render(runbook_map: dict) -> str:
    """The map as JSON text: sorted keys, LF line ends, one final line break. Same input, same bytes."""
    return json.dumps(runbook_map, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rules", type=Path, default=RULES, help="Prometheus rule file")
    parser.add_argument("--runbooks", type=Path, default=RUNBOOKS, help="folder of the runbook files")
    parser.add_argument("--base-url", default=BASE_URL, help="URL prefix of the runbook files")
    parser.add_argument("--out", type=Path, help="write the map here")
    args = parser.parse_args(argv)
    try:
        runbook_map = build(args.rules, args.runbooks, args.base_url)
    except MapError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(render(runbook_map), encoding="utf-8", newline="\n")
        print(f"wrote {args.out}")
    for alert, entry in runbook_map.items():
        print(f"{alert}  {entry['url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
