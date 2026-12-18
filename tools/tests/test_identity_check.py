"""tools/identity_check.py with fake AWS clients; the role documents are the golden files."""

from __future__ import annotations

import copy
import json
import re
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from tools import identity_check as ic

REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "bootstrap" / "tests" / "golden"
ACCOUNT = "111122223333"
CALLER = f"arn:aws:sts::{ACCOUNT}:assumed-role/reader/botocore-session-1"


def golden(role: str) -> dict:
    return json.loads((GOLDEN / f"{role}.json").read_text(encoding="utf-8"))["inline_policies"][role]


class AwsFailure(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": code}}


def as_list(value) -> list[str]:
    return [value] if isinstance(value, str) else list(value or [])


def grants(document: dict, action: str, resources: list[str]) -> bool:
    """A small stand-in for IAM: an Allow statement naming the action, on one of the resources if any."""
    for statement in document["Statement"]:
        if statement["Effect"] != "Allow":
            continue
        if not any(fnmatchcase(action.lower(), pattern.lower()) for pattern in as_list(statement["Action"])):
            continue
        if not resources:
            return True
        if any(fnmatchcase(resource, pattern) for resource in resources for pattern in as_list(statement["Resource"])):
            return True
    return False


class FakeIam:
    def __init__(self, roles: dict[str, dict]):
        self.roles = roles  # role -> {"inline": {name: doc}, "attached": {name: doc}}
        self.simulations: list[dict] = []
        self.missing: set[str] = set()

    def get_role(self, RoleName):
        if RoleName in self.missing:
            raise AwsFailure("NoSuchEntity")
        path = "/rl/" if RoleName == "rl-agent" else "/"
        return {"Role": {"Arn": f"arn:aws:iam::{ACCOUNT}:role{path}{RoleName}"}}

    def list_role_policies(self, RoleName):
        return {"PolicyNames": list(self.roles[RoleName]["inline"])}

    def list_attached_role_policies(self, RoleName):
        return {"AttachedPolicies": [{"PolicyName": name, "PolicyArn": f"arn:aws:iam::{ACCOUNT}:policy/{name}"}
                                     for name in self.roles[RoleName].get("attached", {})]}

    def get_role_policy(self, RoleName, PolicyName):
        return {"PolicyDocument": self.roles[RoleName]["inline"][PolicyName]}

    def get_policy(self, PolicyArn):
        return {"Policy": {"DefaultVersionId": "v3"}}

    def get_policy_version(self, PolicyArn, VersionId):
        name = PolicyArn.rsplit("/", 1)[1]
        for role in self.roles.values():
            if name in role.get("attached", {}):
                return {"PolicyVersion": {"Document": role["attached"][name]}}
        raise AssertionError(PolicyArn)

    def simulate_principal_policy(self, PolicySourceArn, ActionNames, ContextEntries, ResourceArns=None):
        self.simulations.append({"arn": PolicySourceArn, "context": ContextEntries})
        role = self.roles[PolicySourceArn.rsplit("/", 1)[1]]
        docs = [*role["inline"].values(), *role.get("attached", {}).values()]
        resources = ResourceArns or []
        return {"EvaluationResults": [
            {"EvalActionName": action, "EvalResourceName": resources[0] if resources else "*",
             "EvalDecision": "allowed" if any(grants(d, action, resources) for d in docs) else "implicitDeny"}
            for action in ActionNames
        ]}


class FakeAnalyzer:
    def __init__(self, refuse: str | None = None, always: str | None = None):
        self.refuse, self.always, self.calls = refuse, always, 0

    def check_access_not_granted(self, policyDocument, access, policyType):
        self.calls += 1
        assert policyType == "IDENTITY_POLICY" and len(access) == 1
        if self.refuse:
            raise AwsFailure(self.refuse)
        if self.always:
            return {"result": self.always}
        document = json.loads(policyDocument)
        resources = access[0].get("resources", [])
        hit = [a for a in access[0]["actions"] if grants(document, a, resources)]
        if hit:
            return {"result": "FAIL", "message": f"The policy document grants access: {', '.join(hit)}."}
        return {"result": "PASS"}


class FakeSts:
    def get_caller_identity(self):
        return {"Account": ACCOUNT, "Arn": CALLER}


class FakeSession:
    def __init__(self, iam: FakeIam, analyzer: FakeAnalyzer):
        self.clients = {"iam": iam, "accessanalyzer": analyzer, "sts": FakeSts()}

    def client(self, name, region_name=None):
        assert region_name == ic.REGION
        return self.clients[name]


def roles() -> dict[str, dict]:
    return {role: {"inline": {role: golden(role)}} for role in ic.ROLES}


def session(iam=None, analyzer=None) -> FakeSession:
    return FakeSession(iam or FakeIam(roles()), analyzer or FakeAnalyzer())


def quiet(*_args) -> None:
    pass


def checks(report: dict, role: str) -> dict[str, dict]:
    return {check["name"]: check for check in report["roles"][role]["checks"]}


def test_the_golden_roles_pass_every_check_and_the_control_fails():
    report = ic.run(session(), log=quiet)
    assert report["method"] == ic.CHECK
    assert report["summary"] == {"checks": 16, "as_expected": 16}
    for role in ic.ROLES:
        found = checks(report, role)
        assert set(found) == {"policy-shape", "ssm", "lambda", "state-bucket", "iam", "step-functions", "ec2", "control-model"}
        assert found["control-model"]["result"] == "FAIL" and found["control-model"]["as_expected"]
        assert all(found[name]["result"] == "PASS" for name in found if name != "control-model")


def test_the_groups_are_the_six_of_the_brief_with_exact_actions():
    assert [name for name, _, _ in ic.NOT_GRANTED] == ["ssm", "lambda", "state-bucket", "iam", "step-functions", "ec2"]
    for _, actions, _ in (*ic.NOT_GRANTED, ic.CONTROL):
        for action in actions:
            assert re.fullmatch(r"[a-z0-9-]+:[A-Za-z]+", action), action  # no wildcard
    assert ic.resources_for(ic.NOT_GRANTED[2][2], ACCOUNT) == [
        f"arn:aws:s3:::tfstate-{ACCOUNT}-eu-north-1", f"arn:aws:s3:::tfstate-{ACCOUNT}-eu-north-1/*"]


def test_a_granted_action_fails_its_group_and_the_run():
    widened = roles()
    widened["rl-agent"]["inline"]["rl-agent"] = copy.deepcopy(golden("rl-agent"))
    widened["rl-agent"]["inline"]["rl-agent"]["Statement"].append(
        {"Effect": "Allow", "Action": "ssm:SendCommand", "Resource": "*"})
    factory = lambda **_: session(FakeIam(widened))  # noqa: E731
    assert ic.main([], session_factory=factory) == 1
    report = ic.run(session(FakeIam(widened)), log=quiet)
    ssm = checks(report, "rl-agent")["ssm"]
    assert ssm["result"] == "FAIL" and not ssm["as_expected"]
    assert "ssm:SendCommand" in ssm["detail"][0]
    assert checks(report, "rl-triage")["ssm"]["result"] == "PASS"


def test_a_checker_that_passes_everything_is_caught_by_the_control():
    report = ic.run(session(analyzer=FakeAnalyzer(always="PASS")), log=quiet)
    assert report["summary"] == {"checks": 16, "as_expected": 14}
    assert not checks(report, "rl-triage")["control-model"]["as_expected"]


def test_an_attached_policy_fails_the_shape_and_is_checked_too():
    extra = roles()
    extra["rl-triage"]["attached"] = {"wide": {"Statement": [{"Effect": "Allow", "Action": "iam:PassRole", "Resource": "*"}]}}
    report = ic.run(session(FakeIam(extra)), log=quiet)
    found = checks(report, "rl-triage")
    assert found["policy-shape"]["result"] == "FAIL"
    assert found["policy-shape"]["policies"] == ["inline:rl-triage", "attached:wide"]
    assert found["iam"]["result"] == "FAIL" and found["iam"]["detail"][0].startswith("attached:wide:")


def test_a_refused_access_analyzer_falls_back_to_the_simulator_with_the_region():
    iam = FakeIam(roles())
    analyzer = FakeAnalyzer(refuse="AccessDeniedException")
    messages: list[str] = []
    report = ic.run(session(iam, analyzer), log=messages.append)
    assert analyzer.calls == 1
    assert report["method"] == ic.SIMULATE
    assert report["summary"] == {"checks": 16, "as_expected": 16}
    assert iam.simulations and all(
        s["context"] == [{"ContextKeyName": "aws:RequestedRegion", "ContextKeyValues": ["eu-north-1"], "ContextKeyType": "string"}]
        for s in iam.simulations)
    assert any("refused" in m for m in messages)


def test_the_simulator_reports_an_allowed_action():
    widened = roles()
    widened["rl-triage"]["inline"]["rl-triage"] = copy.deepcopy(golden("rl-triage"))
    widened["rl-triage"]["inline"]["rl-triage"]["Statement"].append(
        {"Effect": "Allow", "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::tfstate-{ACCOUNT}-eu-north-1/*"})
    report = ic.run(session(FakeIam(widened)), method="simulate", log=quiet)
    bucket = checks(report, "rl-triage")["state-bucket"]
    assert bucket["result"] == "FAIL" and "s3:GetObject" in bucket["detail"][0]


def test_a_refusal_with_the_method_fixed_and_any_other_aws_error_exit_2(capsys):
    refused = lambda **_: session(analyzer=FakeAnalyzer(refuse="AccessDeniedException"))  # noqa: E731
    assert ic.main(["--method", "check"], session_factory=refused) == 2
    iam = FakeIam(roles())
    iam.missing.add("rl-agent")
    assert ic.main([], session_factory=lambda **_: session(iam)) == 2
    assert "NoSuchEntity" in capsys.readouterr().out


def test_a_bug_is_not_turned_into_an_aws_error():
    class Broken(FakeAnalyzer):
        def check_access_not_granted(self, **_):
            raise KeyError("bug")

    with pytest.raises(KeyError):
        ic.run(session(analyzer=Broken()), log=quiet)


def test_the_saved_report_is_masked(tmp_path):
    report = ic.mask_tree(ic.run(session(), log=quiet))
    path = ic.save(report, tmp_path)
    text = path.read_text(encoding="utf-8")
    assert path.name == f"identity-{report['date']}.json"
    assert ACCOUNT not in text and not re.search(r"(?<!\d)\d{12}(?!\d)", text)
    assert "arn:aws:iam::<account>:role/rl/rl-agent" in text
    assert json.loads(text)["summary"] == {"checks": 16, "as_expected": 16}


def test_main_prints_the_summary(capsys):
    assert ic.main([], session_factory=lambda **_: session()) == 0
    assert "method CheckAccessNotGranted: 16 of 16 checks as expected" in capsys.readouterr().out
