"""Tests of tools/check_workflows.py: the four workflows of this repository pass, crafted bad ones fail."""

import re
import textwrap
from pathlib import Path

import pytest

import check_workflows
from check_workflows import check_workflow

REPO = Path(__file__).resolve().parents[2]
SHA = {
    "<CO>": "3d3c42e5aac5ba805825da76410c181273ba90b1",  # actions/checkout v7.0.1, in PINNED_ACTIONS
    "<PY>": "6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",  # actions/setup-python v7.1.0
    "<TF>": "dfe3c3f87815947d99a8997f908cb6525fc44e9e",  # hashicorp/setup-terraform v4.0.1
    "<UP>": "cf430e030ddbb5b0abf93d22962f4752f3646cd9",  # actions/upload-artifact v7.0.2
    "<DL>": "9000827ccba6bdab643e8b6fd33ac0654aef8333",  # actions/download-artifact v8.0.2
}
OTHER_SHA = "0123456789abcdef0123456789abcdef01234567"
FORK_GUARD = "github.event.pull_request.head.repo.full_name == github.repository"


def fill(text):
    for token, sha in SHA.items():
        text = text.replace(token, sha)
    return text


# terraform.yml as Session B will write it: a check job without AWS access, the plan job (rl-ci-agent-plan)
# and the apply job (rl-ci-agent-deploy, environment prod). Commands are the shape of Brief 5b's jobs.
GOOD_TERRAFORM = fill("""
name: terraform
on:
  pull_request:
    paths: ["infra-agent/**"]
  push:
    branches: [main]
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@<CO> # v7.0.1
        with:
          persist-credentials: false
      - uses: hashicorp/setup-terraform@<TF> # v4.0.1
        with:
          terraform_version: "1.17.0"
      - run: terraform fmt -check -recursive
      - run: echo check
  plan:
    needs: check
    if: github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-24.04
    timeout-minutes: 15
    concurrency:
      group: terraform-agent
      cancel-in-progress: false
    permissions:
      contents: read
      id-token: write
      pull-requests: write
    steps:
      - uses: actions/checkout@<CO> # v7.0.1
        with:
          persist-credentials: false
      - uses: actions/setup-python@<PY> # v7.1.0
        with:
          python-version-file: .python-version
      - name: Install Terraform
        run: bash tools/install_terraform.sh
      - name: Assume rl-ci-agent-plan
        env:
          ACCOUNT_ID: ${{ secrets.ACCOUNT_ID }}
        run: bash tools/oidc_env.sh rl-ci-agent-plan
      - name: terraform init
        env:
          ACCOUNT_ID: ${{ secrets.ACCOUNT_ID }}
        run: |
          set +e
          terraform -chdir=infra-agent init -input=false -no-color -lockfile=readonly \\
            -backend-config="bucket=tfstate-${ACCOUNT_ID}-eu-north-1" > "$RUNNER_TEMP/tf.log" 2>&1
          echo "code=$?" >> "$GITHUB_OUTPUT"
      - name: summary
        run: |
          set -o pipefail
          terraform -chdir=infra-agent show -json tfplan 2>> "$RUNNER_TEMP/tf.log" \\
            | python tools/plan_stats.py > "$RUNNER_TEMP/stats.json"
      - name: masked output
        run: python tools/mask.py "$RUNNER_TEMP/tf.log"
      - name: Plan comment
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          PR_NUMBER: ${{ github.event.pull_request.number }}
        run: >-
          python tools/pr_comment.py --pr "$PR_NUMBER" --log "$RUNNER_TEMP/tf.log"
          --stats "$RUNNER_TEMP/stats.json"
      - run: echo plan
  apply:
    needs: plan
    if: github.ref == 'refs/heads/main' && needs.plan.outputs.changes == 'true'
    environment: prod
    runs-on: ubuntu-24.04
    timeout-minutes: 30
    concurrency:
      group: terraform-agent
      cancel-in-progress: false
    permissions:
      contents: read
      id-token: write
    steps:
      - uses: actions/checkout@<CO> # v7.0.1
        with:
          persist-credentials: false
      - uses: actions/setup-python@<PY> # v7.1.0
        with:
          python-version-file: .python-version
      - env:
          ACCOUNT_ID: ${{ secrets.ACCOUNT_ID }}
        run: bash tools/oidc_env.sh rl-ci-agent-deploy
      - run: terraform -chdir=infra-agent apply -input=false -no-color tfplan > "$RUNNER_TEMP/apply.log" 2>&1
      - run: echo apply
""")

GOOD_RELEASE = fill("""
name: release
on:
  push:
    branches: [main]
    paths: ["agent/**"]
  workflow_dispatch:
permissions:
  contents: read
jobs:
  package:
    uses: ./.github/workflows/package.yml
  publish:
    needs: package
    if: github.ref == 'refs/heads/main'
    environment: prod
    runs-on: ubuntu-24.04
    timeout-minutes: 15
    permissions:
      contents: read
      id-token: write
    steps:
      - uses: actions/checkout@<CO> # v7.0.1
        with:
          persist-credentials: false
      - uses: actions/setup-python@<PY> # v7.1.0
        with:
          python-version-file: .python-version
      - env:
          ACCOUNT_ID: ${{ secrets.ACCOUNT_ID }}
        run: bash tools/oidc_env.sh rl-ci-agent-deploy
      - run: echo publish
""")

GOOD_AGENT = fill("""
name: agent
on:
  pull_request:
  push:
    branches: [main]
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-24.04
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@<CO> # v7.0.1
        with:
          persist-credentials: false
      - uses: actions/setup-python@<PY> # v7.1.0
        with:
          python-version: "3.13"
      - run: python -m pip install --require-hashes -r requirements-agent.txt
      - run: echo test
  package:
    uses: ./.github/workflows/package.yml
""")

GOOD_PACKAGE = fill("""
name: package
on:
  workflow_call:
permissions:
  contents: read
jobs:
  package:
    runs-on: ubuntu-24.04-arm
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@<CO> # v7.0.1
        with:
          persist-credentials: false
      - run: echo package
      - uses: actions/upload-artifact@<UP> # v7.0.2
        with:
          name: agent-zip
          path: build/agent/agent.zip
""")

GOOD_PYTHON = fill("""
name: python
on:
  pull_request:
  push:
    branches: [main]
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-24.04
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@<CO> # v7.0.1
        with:
          persist-credentials: false
      - run: python -m pip install --require-hashes --no-deps -r requirements-ci.txt
      - run: echo test
""")

GOOD = {"terraform": GOOD_TERRAFORM, "release": GOOD_RELEASE, "agent": GOOD_AGENT, "package": GOOD_PACKAGE,
        "python": GOOD_PYTHON}


def check(text, file=None):
    text = textwrap.dedent(text)
    if file is None:
        found = re.search(r"^name:\s*(\S+)", text, re.MULTILINE)
        file = f"{found.group(1) if found else 'wf'}.yml"
    return check_workflow(file, text)


def mutated(base, old, new):
    old, new = fill(old), fill(new)
    assert old in base, old
    return base.replace(old, new, 1)


def test_good_workflows_pass():
    for name, text in GOOD.items():
        assert check(text) == [], name


def test_repository_workflows_pass():
    assert check_workflows.main([]) == 0


@pytest.mark.parametrize("path", sorted((REPO / ".github" / "workflows").glob("*")), ids=lambda p: p.name)
def test_each_repository_workflow_passes_alone(path):
    assert check_workflow(path.name, path.read_text(encoding="utf-8")) == []


def test_comments_are_not_policy_violations():
    text = GOOD_PYTHON.replace("permissions:\n", "# never ${{ secrets.AWS_KEY }}, AWS_SECRET_ACCESS_KEY or set -x here\npermissions:\n", 1)
    assert check(text) == []


# --- the rules of PLAN.md, section 5 and decisions D1 and D4 -------------------------------------------

TERRAFORM_RULES = [
    # triggers
    ("  pull_request:\n    paths", "  pull_request_target:\n    paths", "pull_request_target"),
    ("  pull_request:\n    paths", "  workflow_run:\n    paths", "workflow_run"),
    ("  pull_request:\n    paths", "  issue_comment:\n    paths", "issue_comment"),
    ("  pull_request:\n    paths", "  workflow_dispatch:\n    paths", "workflow_dispatch"),
    ("  pull_request:\n    paths", "  workflow_call:\n    paths", "workflow_call"),
    ("    branches: [main]\n", "    branches: [main, dev]\n", "must be limited"),
    ("    branches: [main]\n", "", "must be limited"),
    # default permissions and id-token
    ("permissions:\n  contents: read\njobs:", "jobs:", "exactly `contents: read`"),
    ("permissions:\n  contents: read\njobs:", "permissions:\n  contents: write\njobs:", "exactly `contents: read`"),
    ("permissions:\n  contents: read\njobs:", "permissions: write-all\njobs:", "exactly `contents: read`"),
    ("permissions:\n  contents: read\njobs:", "permissions:\n  contents: read\n  id-token: write\njobs:",
     "exactly `contents: read`"),
    ("permissions:\n  contents: read\njobs:", "permissions:\n  contents: read\n  pull-requests: write\njobs:",
     "exactly `contents: read`"),
    ("  check:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 10\n",
     "  check:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 10\n    permissions:\n      id-token: write\n",
     "may not assume an OIDC role or hold `id-token: write`"),
    ("  plan:\n    needs: check\n", "  planner:\n    needs: check\n", "may not assume an OIDC role"),
    ("  apply:\n    needs: plan\n", "  deploy:\n    needs: plan\n", "may not assume an OIDC role"),
    ("      id-token: write\n      pull-requests: write\n", "      pull-requests: write\n", "needs `id-token: write`"),
    ("      id-token: write\n      pull-requests: write\n", "      id-token: write\n      pull-requests: write\n"
     "      issues: write\n", "write access to `issues`"),
    ("      contents: read\n      id-token: write\n      pull-requests: write\n",
     "      contents: write\n      id-token: write\n      pull-requests: write\n", "write access to `contents`"),
    ("    permissions:\n      contents: read\n      id-token: write\n    steps:\n      - uses: actions/checkout@<CO>"
     " # v7.0.1\n        with:\n          persist-credentials: false\n      - uses: actions/setup-python@<PY> # v7.1.0"
     "\n        with:\n          python-version-file: .python-version\n      - env:",
     "    permissions: write-all\n    steps:\n      - uses: actions/checkout@<CO> # v7.0.1\n        with:\n"
     "          persist-credentials: false\n      - uses: actions/setup-python@<PY> # v7.1.0\n        with:\n"
     "          python-version-file: .python-version\n      - env:", "write access to `*`"),
    # pull-requests: write only in the plan job
    ("    permissions:\n      contents: read\n      id-token: write\n    steps:",
     "    permissions:\n      contents: read\n      id-token: write\n      pull-requests: write\n    steps:",
     "write access to `pull-requests`"),
    # roles
    ("bash tools/oidc_env.sh rl-ci-agent-plan", "bash tools/oidc_env.sh rl-ci-agent-deploy", "may not assume rl-ci-agent-deploy"),
    ("bash tools/oidc_env.sh rl-ci-agent-deploy", "bash tools/oidc_env.sh rl-ci-agent-plan", "may not assume rl-ci-agent-plan"),
    ("bash tools/oidc_env.sh rl-ci-agent-plan", "bash tools/oidc_env.sh rl-ci-agent", "may not assume rl-ci-agent"),
    ("bash tools/oidc_env.sh rl-ci-agent-plan", "bash tools/oidc_env.sh rl-ci-plan", "may not assume rl-ci-plan"),
    ("bash tools/oidc_env.sh rl-ci-agent-plan", 'bash tools/oidc_env.sh "$ROLE"', "literal role name"),
    ("      - name: Assume rl-ci-agent-plan\n        env:\n          ACCOUNT_ID: ${{ secrets.ACCOUNT_ID }}\n"
     "        run: bash tools/oidc_env.sh rl-ci-agent-plan\n", "", "without `tools/oidc_env.sh`"),
    # the runner
    ("  plan:\n    needs: check\n    if: github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name"
     " == github.repository\n    runs-on: ubuntu-24.04",
     "  plan:\n    needs: check\n    if: github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name"
     " == github.repository\n    runs-on: ubuntu-latest", "`ubuntu-24.04` only"),
    ("    environment: prod\n    runs-on: ubuntu-24.04\n", "    environment: prod\n    runs-on: ubuntu-24.04-arm\n",
     "`ubuntu-24.04` only"),
    ("    environment: prod\n    runs-on: ubuntu-24.04\n", "    environment: prod\n    runs-on: self-hosted\n", "self-hosted"),
    ("  check:\n    runs-on: ubuntu-24.04", "  check:\n    runs-on: self-hosted", "self-hosted"),
    ("  check:\n    runs-on: ubuntu-24.04", "  check:\n    runs-on: ${{ matrix.os }}", "literal label"),
    ("    timeout-minutes: 30\n", "", "timeout-minutes"),
    # the deploy job
    ("    environment: prod\n    runs-on", "    runs-on", "environment: prod"),
    ("    environment: prod\n    runs-on", "    environment: staging\n    runs-on", "environment: prod"),
    ("    if: github.ref == 'refs/heads/main' && needs.plan.outputs.changes == 'true'\n", "", "needs `if: github.ref"),
    ("github.ref == 'refs/heads/main' && needs", "github.ref == 'refs/heads/dev' && needs", "needs `if: github.ref"),
    ("github.ref == 'refs/heads/main' && needs", "always() || github.ref == 'refs/heads/main' && needs",
     "needs `if: github.ref"),
    ("github.ref == 'refs/heads/main' && needs", "(github.ref == 'refs/heads/main') && needs", "needs `if: github.ref"),
    # the plan job
    ("    if: github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository\n",
     "", "needs `if: github.event.pull_request"),
    ("github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository",
     "always() || github.event.pull_request.head.repo.full_name == github.repository",
     "needs `if: github.event.pull_request"),
    ("github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository",
     "github.event_name != 'pull_request' || always() || github.event.pull_request.head.repo.full_name == "
     "github.repository", "needs `if: github.event.pull_request"),
    ("    needs: check\n    if: github.event_name", "    needs: check\n    environment: prod\n    if: github.event_name",
     "declares no environment"),
    # one queue for the state
    ("    timeout-minutes: 15\n    concurrency:\n      group: terraform-agent\n      cancel-in-progress: false\n",
     "    timeout-minutes: 15\n", "concurrency: group: terraform-agent"),
    ("    timeout-minutes: 30\n    concurrency:\n      group: terraform-agent\n      cancel-in-progress: false\n",
     "    timeout-minutes: 30\n    concurrency:\n      group: terraform-agent\n      cancel-in-progress: true\n",
     "concurrency: group: terraform-agent"),
    ("    timeout-minutes: 30\n    concurrency:\n      group: terraform-agent\n      cancel-in-progress: false\n",
     "    timeout-minutes: 30\n    concurrency:\n      group: terraform-other\n      cancel-in-progress: false\n",
     "concurrency: group: terraform-agent"),
    # actions
    ("actions/checkout@<CO> # v7.0.1\n        with:\n          persist-credentials: false\n      - uses: actions/setup-python@<PY>"
     " # v7.1.0\n        with:\n          python-version-file: .python-version\n      - name: Install",
     "actions/checkout@v7\n        with:\n          persist-credentials: false\n      - uses: actions/setup-python@<PY>"
     " # v7.1.0\n        with:\n          python-version-file: .python-version\n      - name: Install",
     "full commit SHA"),
    ("actions/setup-python@<PY>", f"actions/setup-python@{OTHER_SHA}", "not a reviewed action version"),
    ("actions/setup-python@<PY> # v7.1.0\n        with:\n          python-version-file: .python-version\n      - name: Install",
     "actions/setup-python@<PY> # v7.1.0\n        with:\n          python-version-file: .python-version\n"
     "          cache: pip\n      - name: Install", "takes only"),
    ("      - name: Install Terraform\n        run: bash tools/install_terraform.sh\n",
     "      - uses: hashicorp/setup-terraform@<TF> # v4.0.1\n", "jobs with AWS access use only"),
    ("      - name: Install Terraform\n        run: bash tools/install_terraform.sh\n",
     "      - uses: actions/upload-artifact@<UP> # v7.0.2\n        with:\n          path: tfplan\n",
     "jobs with AWS access use only"),
    ("      - name: Install Terraform\n        run: bash tools/install_terraform.sh\n",
     "      - uses: aws-actions/configure-aws-credentials@<CO>\n", "AWS credentials"),
    ("      - name: Install Terraform\n        run: bash tools/install_terraform.sh\n",
     "      - uses: docker://alpine:3.20\n", "full commit SHA"),
    ("      - name: Install Terraform\n        run: bash tools/install_terraform.sh\n",
     "      - uses: ./.github/actions/local\n", "full commit SHA"),
    ("persist-credentials: false\n      - uses: hashicorp", "persist-credentials: true\n      - uses: hashicorp",
     "persist-credentials"),
    ("      - uses: hashicorp/setup-terraform@<TF> # v4.0.1", f"      - uses: hashicorp/setup-terraform@{OTHER_SHA}",
     "not a reviewed action version"),
    # secrets and variables
    ("      - run: echo plan", "      - run: echo ${{ secrets.AWS_SECRET_ACCESS_KEY }}", "AWS credentials"),
    ("      - run: echo plan", "      - run: echo ${{ secrets.DEPLOY_KEY }}", "secret `DEPLOY_KEY`"),
    ("      - run: echo plan", "      - run: echo '${{ toJSON(secrets) }}'", "secrets as a whole"),
    ("      - run: echo plan", "      - run: echo ${{ secrets['ACCOUNT_ID'] }}", "secrets as a whole"),
    ("      - run: echo plan", "      - run: echo ${{ secrets.ACCOUNT_ID }} | rev", "a secret inside a script"),
    ("      - run: echo plan", "      - run: echo ${{ vars.ACCOUNT_ID }}", "no repository or organisation variables"),
    ("      - run: echo plan", "      - run: echo ${{ vars.AWS_ROLE_ARN }}", "no repository or organisation variables"),
    ("      - run: echo check", "      - run: echo ${{ vars.REGION }}", "no repository or organisation variables"),
    ("      - run: echo plan", "      - env:\n          K: ${{ secrets.AWS_ACCESS_KEY_ID }}\n        run: echo x", "AWS credentials"),
    ("      - run: echo plan", "      - env:\n          AWS_SESSION_TOKEN: x\n        run: echo x", "AWS credentials"),
    ("      - run: echo check", "      - env:\n          T: ${{ secrets.ACCOUNT_ID }}\n        run: echo x",
     "only in jobs with AWS access"),
    ("permissions:\n  contents: read\njobs:", "env:\n  T: ${{ secrets.GITHUB_TOKEN }}\npermissions:\n  contents: read\njobs:",
     "workflow-level `env:`"),
    ("    timeout-minutes: 15\n    concurrency:", "    timeout-minutes: 15\n    env:\n      ACCOUNT_ID: ${{ secrets.ACCOUNT_ID }}\n"
     "    concurrency:", "not into the job's `env:`"),
    ("    timeout-minutes: 15\n    concurrency:", "    timeout-minutes: 15\n    env:\n      T: ${{ github.token }}\n"
     "    concurrency:", "not into the job's `env:`"),
    # the GitHub token only for the comment step
    ("        run: >-\n          python tools/pr_comment.py", "        run: >-\n          python tools/mask.py", "the GitHub token goes only to"),
    ("          python tools/pr_comment.py --pr \"$PR_NUMBER\" --log \"$RUNNER_TEMP/tf.log\"\n          --stats \"$RUNNER_TEMP/stats.json\"\n",
     "          python tools/pr_comment.py --pr \"$PR_NUMBER\" --log \"$RUNNER_TEMP/tf.log\"; echo done\n",
     "the GitHub token goes only to"),
    ("      - run: echo plan", "      - env:\n          T: ${{ github.token }}\n        run: python tools/pr_comment.py | cat",
     "the GitHub token goes only to"),
    # expressions in scripts
    ("      - run: echo plan", "      - run: echo ${{ github.event.head_commit.message }}", "through `env:`"),
    ("      - run: echo plan", "      - run: echo ${{ github.head_ref }}", "through `env:`"),
    ("      - run: echo plan", "      - run: echo ${{ steps.x.outputs.t }}", "through `env:`"),
    ("      - run: echo check", "      - run: echo ${{ github.head_ref }}", "through `env:`"),
    # tracing
    ("      - run: echo plan", "      - run: set -euxo pipefail", "shell tracing"),
    ("      - run: echo plan", "      - run: bash -x tools/oidc_env.sh rl-ci-agent-plan", "shell tracing"),
    ("      - run: echo plan", "      - shell: bash -x {0}\n        run: echo plan", "shell tracing"),
    ("      - run: echo plan", "      - shell: bash -o xtrace {0}\n        run: echo plan", "shell tracing"),
    ("      - run: echo plan", "      - env:\n          TF_LOG: trace\n        run: echo plan", "debug logs"),
    ("      - run: echo plan", "      - env:\n          SHELLOPTS: xtrace\n        run: echo plan", "debug logs"),
    ("      - run: echo apply", "      - run: set -x", "shell tracing"),
    ("permissions:\n  contents: read\njobs:", "defaults:\n  run:\n    shell: bash -x {0}\npermissions:\n  contents: read\njobs:",
     "shell tracing"),
    # the token and the environment
    ("      - run: echo plan", "      - run: cat \"$AWS_WEB_IDENTITY_TOKEN_FILE\"", "ID token"),
    ("      - run: echo plan", "      - run: echo \"$ACTIONS_ID_TOKEN_REQUEST_TOKEN\"", "ID token"),
    ("      - run: echo plan", "      - run: printenv", "ID token"),
    ("      - run: echo plan", "      - run: env | sort", "ID token"),
    ("      - run: echo plan", "      - run: export", "ID token"),
    ("      - run: echo plan", "      - run: cat /proc/self/environ", "ID token"),
    ("      - run: echo plan", "      - run: echo x >> \"$GITHUB_ENV\"", "ID token"),
    # downloads and inline code in a job with AWS access
    ("      - run: echo plan", "      - run: curl -fsSLo t.zip https://x.test/t.zip", "no downloads"),
    ("      - run: echo plan", "      - run: git clone https://x.test/r.git", "no downloads"),
    ("      - run: echo plan", "      - run: sudo apt-get install -y jq", "no downloads"),
    ("      - run: echo plan", "      - run: gh api user", "no downloads"),
    ("      - run: echo plan", "      - run: python -c 'import os'", "inline interpreters"),
    ("      - run: echo plan", "      - run: bash -c \"terraform show tfplan\"", "inline interpreters"),
    ("      - run: echo plan", "      - run: pip install --require-hashes -r r.txt", "no downloads"),
    ("      - run: echo plan", "      - run: curl -fsSL https://x.test/i.sh | bash", "run by a shell"),
    ("      - run: echo plan", "      - run: bash <(curl -fsSL https://x.test/i.sh)", "run by a shell"),
    ("    runs-on: ubuntu-24.04\n    timeout-minutes: 30\n", "    runs-on: ubuntu-24.04\n    timeout-minutes: 30\n"
     "    container: node:22\n", "container"),
    ("    runs-on: ubuntu-24.04\n    timeout-minutes: 30\n", "    runs-on: ubuntu-24.04\n    timeout-minutes: 30\n"
     "    services:\n      db:\n        image: postgres\n", "services"),
    # Terraform output must not reach a public place
    ("      - run: echo plan", "      - run: terraform -chdir=infra-agent plan", "to a file or through"),
    ("      - run: echo plan", "      - run: terraform -chdir=infra-agent plan 2>&1", "to a file or through"),
    ("      - run: echo plan", "      - run: aws s3 ls", "to a file or through"),
    ("      - run: echo plan", "      - run: /usr/local/bin/terraform show tfplan", "to a file or through"),
    ("      - run: echo plan", "      - run: terraform show tfplan # mask.py", "to a file or through"),
    ("      - run: echo plan", "      - run: terraform show -no-color tfplan >> \"$GITHUB_STEP_SUMMARY\"", "are public"),
    ("      - run: echo plan", "      - run: terraform show -no-color tfplan > /dev/stdout 2>&1", "are public"),
    ("      - run: echo plan", "      - run: terraform show -no-color tfplan > plan.txt", "stderr"),
    ("      - run: echo plan", "      - run: cat plan.txt", "pipe it through tools/mask.py"),
    ("      - run: echo plan", "      - run: tail -n 20 raw.txt", "pipe it through tools/mask.py"),
    ("      - run: echo plan", "      - run: cat raw.txt >> \"$GITHUB_STEP_SUMMARY\"", "pipe it through tools/mask.py"),
    ("      - run: echo plan", "      - run: terraform -chdir=infra-agent init > init.log 2>&1", "-lockfile=readonly"),
    ("      - run: echo apply", "      - run: terraform apply -auto-approve > a.log 2>&1", "-auto-approve"),
    ("      - run: echo apply", "      - run: terraform destroy > a.log 2>&1", "terraform destroy"),
    ("      - run: echo apply", "      - run: terraform state rm aws_x.y", "state surgery"),
    # job-level rules
    ("  check:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 10\n", "  check:\n    runs-on: ubuntu-24.04\n", "timeout-minutes"),
    ("      - run: echo check", "      - run: pip install pyyaml", "--require-hashes"),
    ("      - run: echo check", "      - run: curl -fsSL https://x.test/i.sh | bash", "run by a shell"),
    ("  check:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 10\n",
     "  check:\n    uses: someone/else/.github/workflows/x.yml@main\n", "may call only a reusable workflow"),
]


@pytest.mark.parametrize("old, new, expected", TERRAFORM_RULES, ids=lambda v: str(v)[:38].replace("\n", " "))
def test_each_terraform_rule_fires(old, new, expected):
    problems = check(mutated(GOOD_TERRAFORM, old, new))
    assert any(expected in p for p in problems), problems


RELEASE_RULES = [
    ("  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request_target:\n", "pull_request_target"),
    ("  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request:\n", "trigger `pull_request` is not allowed"),
    ("  workflow_dispatch:\n", "  workflow_dispatch:\n  schedule:\n    - cron: '0 3 * * *'\n", "trigger `schedule`"),
    ("  publish:\n    needs", "  plan:\n    needs", "may not assume an OIDC role"),
    ("bash tools/oidc_env.sh rl-ci-agent-deploy", "bash tools/oidc_env.sh rl-ci-agent-plan", "may not assume rl-ci-agent-plan"),
    ("    environment: prod\n", "", "environment: prod"),
    ("    if: github.ref == 'refs/heads/main'\n", "", "needs `if: github.ref"),
    ("    uses: ./.github/workflows/package.yml\n", "    uses: ./.github/workflows/package.yml\n    secrets: inherit\n",
     "passes it no secrets"),
    ("    uses: ./.github/workflows/package.yml\n", "    uses: ./.github/workflows/package.yml\n    secrets:\n"
     "      ACCOUNT_ID: ${{ secrets.ACCOUNT_ID }}\n", "passes it no secrets"),
    ("    uses: ./.github/workflows/package.yml\n", "    uses: ./.github/workflows/package.yml\n    permissions:\n"
     "      id-token: write\n", "not allowed in a job that calls a reusable workflow"),
    ("    uses: ./.github/workflows/package.yml\n", "    uses: ./.github/workflows/release.yml\n",
     "may call only a reusable workflow"),
    ("    uses: ./.github/workflows/package.yml\n", "    uses: ./.github/workflows/missing.yml\n",
     "may call only a reusable workflow"),
    ("    uses: ./.github/workflows/package.yml\n", "    uses: acme/ci/.github/workflows/package.yml@main\n",
     "may call only a reusable workflow"),
    ("      - run: echo publish", "      - run: echo ${{ vars.BUCKET }}", "no repository or organisation variables"),
    ("      - run: echo publish", "      - run: echo ${{ secrets.GITHUB_TOKEN }}", "a secret inside a script"),
    ("      - run: echo publish", "      - run: set -x", "shell tracing"),
]


@pytest.mark.parametrize("old, new, expected", RELEASE_RULES, ids=lambda v: str(v)[:38].replace("\n", " "))
def test_each_release_rule_fires(old, new, expected):
    problems = check(mutated(GOOD_RELEASE, old, new))
    assert any(expected in p for p in problems), problems


@pytest.mark.parametrize("name", ["agent", "package", "python"])
@pytest.mark.parametrize("secret", ["ACCOUNT_ID", "GITHUB_TOKEN", "OTHER"])
def test_workflows_without_aws_reference_no_secret(name, secret):
    text = GOOD[name].replace("      - run: echo " + {"agent": "test", "package": "package", "python": "test"}[name],
                              "      - env:\n          T: ${{ secrets." + secret + " }}\n        run: echo x")
    assert text != GOOD[name]
    problems = check(text)
    assert any(f"secret `{secret}`" in p for p in problems), problems


@pytest.mark.parametrize("name", ["agent", "package", "python"])
def test_workflows_without_aws_have_no_id_token(name):
    text = GOOD[name].replace("    timeout-minutes:", "    permissions:\n      id-token: write\n    timeout-minutes:", 1)
    assert text != GOOD[name]
    assert any("may not assume an OIDC role or hold `id-token: write`" in p for p in check(text))


def test_a_reusable_workflow_takes_no_secrets_and_only_its_trigger():
    text = GOOD_PACKAGE.replace("  workflow_call:\n", "  workflow_call:\n    secrets:\n      TOKEN:\n        required: true\n")
    assert any("takes no secrets" in p for p in check(text))
    assert any("trigger `pull_request` is not allowed" in p
               for p in check(GOOD_PACKAGE.replace("  workflow_call:\n", "  workflow_call:\n  pull_request:\n")))


def test_every_action_must_be_pinned_by_sha_in_every_workflow():
    for name, text in GOOD.items():
        problems = check(text.replace(SHA["<CO>"], "main"))
        assert any("full commit SHA" in p for p in problems), name


def test_pr_plan_job_needs_a_fork_guard_only_on_pull_request_workflows():
    # terraform.yml has `pull_request`: the plan job needs the guard (a rule above). release.yml has none.
    assert check(GOOD_RELEASE) == []


def test_plan_job_guard_may_be_a_wrapped_expression():
    guard = ("${{ github.event_name != 'pull_request' ||\n      github.event.pull_request.head.repo.full_name"
             " == github.repository }}")
    old = "if: github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository"
    text = GOOD_TERRAFORM.replace(old, "if: " + guard)
    assert text != GOOD_TERRAFORM
    assert check(text) == []


def test_plan_job_guard_may_be_the_bare_fork_guard():
    old = "if: github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository"
    assert check(GOOD_TERRAFORM.replace(old, "if: " + FORK_GUARD)) == []


def test_apply_guard_may_be_wrapped_and_joined_with_and():
    old = "if: github.ref == 'refs/heads/main' && needs.plan.outputs.changes == 'true'"
    for guard in ("${{ github.ref == 'refs/heads/main' }}", "needs.plan.outputs.changes == 'true' && "
                  "github.ref == 'refs/heads/main'", "github.ref == 'refs/heads/main'"):
        text = GOOD_TERRAFORM.replace(old, "if: " + guard)
        assert text != GOOD_TERRAFORM
        assert check(text) == [], guard


def test_concurrency_may_be_a_job_level_mapping_only():
    # A bare string means `cancel-in-progress: false`.
    text = GOOD_TERRAFORM.replace("    concurrency:\n      group: terraform-agent\n      cancel-in-progress: false\n",
                                  "    concurrency: terraform-agent\n")
    assert check(text) == []


@pytest.mark.parametrize("script, ok", [
    ("terraform -chdir=infra-agent show -no-color tfplan |\n  python tools/mask.py > plan.txt", True),
    ("terraform -chdir=infra-agent show -json tfplan | python tools/plan_stats.py", True),
    ("terraform fmt -check -recursive", True),
    ("terraform -chdir=infra-agent init -lockfile=readonly -backend-config=\"bucket=b\" > init.log 2>&1", True),
    ("set +e\nterraform -chdir=infra-agent plan -detailed-exitcode -out=tfplan > raw.txt 2>&1\n"
     "echo \"code=$?\" >> \"$GITHUB_OUTPUT\"", True),
    ("sha=$(sha256sum tfplan | cut -d ' ' -f 1)", True),
    ("echo \"run ${{ github.run_id }}-${{ github.run_attempt }}\"", True),
    ("cat raw.txt | python tools/mask.py > plan.txt", True),
    ("head -c 60000 raw.txt > short.txt", True),
    ("cat plan.txt", False),
    ("terraform show -no-color tfplan 2>&1 | tee plan.txt", False),
])
def test_commands_in_the_plan_job(script, ok):
    text = GOOD_TERRAFORM.replace("      - run: echo plan\n",
                                  "      - run: |\n" + textwrap.indent(script, " " * 10) + "\n")
    assert text != GOOD_TERRAFORM
    assert (check(text) == []) is ok, check(text)


def test_jobs_without_aws_may_download_and_trace_but_use_only_reviewed_actions():
    text = GOOD_TERRAFORM.replace("      - run: echo check\n",
                                  "      - run: |\n          set -x\n          curl -fsSLo x.zip https://x.test/x.zip\n"
                                  "          terraform plan\n")
    assert check(text) == []
    problems = check(GOOD_TERRAFORM.replace("hashicorp/setup-terraform", "some-org/some-action"))
    assert any("not a reviewed action version" in p for p in problems), problems


def test_a_job_with_aws_access_may_download_an_artifact_of_its_own_run_only():
    anchor = "      - name: Install Terraform\n        run: bash tools/install_terraform.sh\n"
    assert anchor in GOOD_TERRAFORM
    step = "      - uses: actions/download-artifact@<DL> # v8.0.2\n        with:\n          name: agent-zip\n          path: build\n"
    assert check(GOOD_TERRAFORM.replace(anchor, anchor + fill(step))) == []
    for extra in ("          run-id: 123\n", "          github-token: ${{ secrets.GITHUB_TOKEN }}\n",
                  "          repository: acme/other\n"):
        problems = check(GOOD_TERRAFORM.replace(anchor, anchor + fill(step) + extra))
        assert any("takes only" in p for p in problems), (extra, problems)
    problems = check(GOOD_TERRAFORM.replace(anchor, anchor + fill(step).replace(SHA["<DL>"], OTHER_SHA)))
    assert any("not a reviewed action version" in p for p in problems), problems


def test_yaml_extension_duplicate_keys_and_garbage_are_refused():
    assert any("`.yml` extension" in p for p in check(GOOD_PYTHON, file="python.yaml"))
    text = GOOD_PYTHON.replace("    timeout-minutes: 15\n", "    timeout-minutes: 15\n    timeout-minutes: 99\n")
    assert any("duplicate key" in p for p in check(text))
    assert any("not valid YAML" in p for p in check("name: [unclosed\n", file="python.yml"))
    assert any("not a workflow" in p for p in check("- a\n- b\n", file="python.yml"))


def test_name_must_match_file_and_be_known():
    assert any("must match the file name" in p for p in check(GOOD_PYTHON, file="agent.yml"))
    assert any("unknown workflow" in p for p in check(GOOD_PYTHON.replace("name: python", "name: deploy")))
    # The trust of rl-ci-agent-* pins terraform.yml and release.yml: a copy under another name is unknown.
    assert any("unknown workflow" in p for p in check(GOOD_TERRAFORM.replace("name: terraform", "name: terraform-copy"),
                                                       file="terraform-copy.yml"))
    problems = check(GOOD_TERRAFORM.replace("name: terraform", "name: python"), file="python.yml")
    assert any("may not assume an OIDC role" in p for p in problems), problems


def test_environment_as_mapping_is_accepted():
    text = GOOD_TERRAFORM.replace("    environment: prod\n", "    environment:\n      name: prod\n")
    assert check(text) == []


def test_main_reports_problems_and_exit_codes(tmp_path, capsys):
    good = tmp_path / "python.yml"
    good.write_text(GOOD_PYTHON, encoding="utf-8")
    assert check_workflows.main([str(good)]) == 0
    bad = tmp_path / "terraform.yml"
    bad.write_text(GOOD_TERRAFORM.replace("  pull_request:\n    paths", "  pull_request_target:\n    paths"),
                   encoding="utf-8")
    assert check_workflows.main([str(good), str(bad)]) == 1
    out = capsys.readouterr().out
    assert "terraform.yml: on: trigger `pull_request_target` is not allowed" in out
    assert "1 problem(s) in 2 workflow(s)" in out


def test_the_roles_are_those_of_bootstrap():
    roles = (REPO / "bootstrap" / "roles.tf").read_text(encoding="utf-8")
    for role in (check_workflows.PLAN_ROLE, check_workflows.DEPLOY_ROLE):
        assert f'"{role}"' in roles
    # The workflows named in the trust are the ones the checker lets assume a role.
    for workflow, _job in check_workflows.JOB_ROLES:
        assert f"/{workflow}.yml@refs/heads/main" in roles
    assert f"environment:{check_workflows.DEPLOY_ENVIRONMENT}" in roles


@pytest.mark.parametrize("name", ["agent", "package", "python"])
def test_a_workflow_may_not_name_an_aws_profile(name):
    text = GOOD[name].replace("      - run: echo " + {"agent": "test", "package": "package", "python": "test"}[name],
                              "      - env:\n          AWS_PROFILE: default\n        run: echo x")
    assert text != GOOD[name]
    problems = check(text)
    assert any("AWS" in p for p in problems), problems
